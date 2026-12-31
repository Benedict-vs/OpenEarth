"""UNEP-IMEO's published plumes: known sources, and our result beside theirs.

Read-only: nothing here writes to a detection or reaches the retrieval. The table
(6 MB, CC-BY-NC-SA 4.0) is downloaded to ``data_dir/mars_s2l/`` the first time a user
switches the layer on, never at start-up.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import numpy as np
from fastapi import HTTPException
from sqlmodel import Session

from openearth.ee.pixels import GridSpec
from openearth.methane.unep import (
    ATTRIBUTION,
    TABLE_NAME,
    TABLE_URL,
    UnepPlume,
    list_sources,
    outline_overlap,
    parse_table,
    same_image_plumes,
)
from openearth_api.schemas import (
    UnepComparisonOut,
    UnepPlumeOut,
    UnepSourceOut,
    UnepSourcesOut,
)
from openearth_api.services.methane_detections import require_detection

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from openearth.settings import Settings

# Two panels ask at once when the layer is switched on; only one may download.
_download_lock = threading.Lock()


def _download(dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(".part")
    with httpx.stream("GET", TABLE_URL, follow_redirects=True, timeout=60.0) as response:
        response.raise_for_status()
        with partial.open("wb") as fh:
            for block in response.iter_bytes():
                fh.write(block)
    partial.rename(dest)


@lru_cache(maxsize=1)
def _parse(path: Path, _mtime_ns: int) -> list[UnepPlume]:
    with path.open(newline="", encoding="utf-8") as fh:
        return parse_table(fh)


def load_plumes(settings: Settings) -> list[UnepPlume]:
    path = settings.data_dir / "mars_s2l" / TABLE_NAME
    with _download_lock:
        if not path.exists():
            try:
                _download(path)
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"Could not download UNEP's plume table: {exc}") from exc
        try:
            return _parse(path, path.stat().st_mtime_ns)
        except (KeyError, ValueError) as exc:
            raise HTTPException(
                502, f"UNEP's plume table has an unexpected format ({exc!r}); see {path}."
            ) from exc


def _table_end(plumes: list[UnepPlume]) -> date:
    return max(p.time_utc for p in plumes if p.datatake).date()


def sources_out(settings: Settings) -> UnepSourcesOut:
    plumes = load_plumes(settings)
    return UnepSourcesOut(
        sources=[
            UnepSourceOut(
                source_id=s.source_id,
                lat=s.lat,
                lon=s.lon,
                n_plumes=s.n_plumes,
                first=s.first.date(),
                last=s.last.date(),
                last_sentinel2=s.last_sentinel2.date() if s.last_sentinel2 else None,
                q_median_kg_h=s.q_median_kg_h,
            )
            for s in list_sources(plumes)
        ],
        table_end=_table_end(plumes),
        attribution=ATTRIBUTION,
    )


def compare_detection(engine: Engine, settings: Settings, det_id: str) -> UnepComparisonOut:
    """What UNEP published for the image of this detection, computed on every read."""
    with Session(engine) as session:
        row = require_detection(session, det_id)
        scene_id, array_path = row.scene_id, row.array_path
    path = settings.data_dir / array_path
    if not path.exists():
        raise HTTPException(404, f"The stored arrays of detection {det_id!r} are gone.")
    with np.load(path, allow_pickle=False) as npz:
        mask = np.asarray(npz["mask"]).astype(bool)
        grid = GridSpec(**json.loads(str(npz["grid"])))
    plumes = load_plumes(settings)
    out = []
    for plume in same_image_plumes(plumes, scene_id, grid):
        inside, covered = (None, None)
        if mask.any():
            inside, covered = outline_overlap(mask, grid, plume.outline)
        out.append(
            UnepPlumeOut(
                plume_id=plume.plume_id,
                source_id=plume.source_id,
                lat=plume.lat,
                lon=plume.lon,
                q_kg_h=plume.q_kg_h,
                q_sigma_kg_h=plume.q_sigma_kg_h,
                outline={
                    "type": "MultiPolygon",
                    "coordinates": [[ring] for ring in plume.outline],
                },
                mask_in_outline=inside,
                outline_covered=covered,
            )
        )
    return UnepComparisonOut(plumes=out, table_end=_table_end(plumes), attribution=ATTRIBUTION)
