"""UNEP-IMEO's published Sentinel-2/Landsat plumes: known sources, and a comparison.

The MARS-S2L table lists plumes that UNEP's analysts confirmed in single satellite images,
each with the position of its source, an outline and a rate. We use it for two things only:
the source positions, which a user may hand to ``detect.analyze`` like any other point, and
a side-by-side with our own result on the same image. Nothing in the retrieval, the mask or
the rate may import this module, or the comparison would no longer be one.

The table is CC-BY-NC-SA 4.0: it is downloaded at run time and never committed. (139 of its
plumes are calibration events, with position, time, rate and wind: ``calibration_events.json``.)
"""

from __future__ import annotations

import csv
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median

import numpy as np
from numpy.typing import NDArray
from rasterio.features import rasterize
from rasterio.transform import Affine

from openearth.ee.pixels import GridSpec

TABLE_URL = (
    "https://huggingface.co/datasets/UNEP-IMEO/MARS-S2L/resolve/main/validated_images_plumes.csv"
)
TABLE_NAME = "validated_images_plumes.csv"
ATTRIBUTION = "UNEP IMEO, MARS-S2L dataset, CC-BY-NC-SA 4.0"

Outline = list[list[tuple[float, float]]]

_WKT_RING_RE = re.compile(r"\(([^()]+)\)")
# Sensing start of the datatake: field 3 of UNEP's product name, field 1 of an EE scene id.
_PRODUCT_TIME_RE = re.compile(r"^S2[A-Z]_MSIL1C_(\d{8}T\d{6})_")
_SCENE_TIME_RE = re.compile(r"^(\d{8}T\d{6})_")


@dataclass(frozen=True)
class UnepPlume:
    """One published plume. ``lat``/``lon`` is its source, not the middle of the outline."""

    plume_id: str
    source_id: str
    lat: float
    lon: float
    time_utc: datetime
    satellite: str
    datatake: str | None  # None for Landsat
    q_kg_h: float
    q_sigma_kg_h: float
    outline: Outline


@dataclass(frozen=True)
class UnepSource:
    """A known source: every plume published for it, summed up."""

    source_id: str
    lat: float
    lon: float
    n_plumes: int
    first: datetime
    last: datetime
    last_sentinel2: datetime | None  # the Lab can only open Sentinel-2 images
    q_median_kg_h: float


def parse_outline(wkt: str) -> Outline:
    """Rings (lon, lat) of a WKT (MULTI)POLYGON. The few holes in MARS-S2L count as filled."""
    return [
        [(float(x), float(y)) for x, y in (point.split()[:2] for point in ring.split(","))]
        for ring in _WKT_RING_RE.findall(wkt)
    ]


def parse_table(lines: Iterable[str]) -> list[UnepPlume]:
    """Read ``validated_images_plumes.csv``. A missing column raises: the format changed."""
    csv.field_size_limit(sys.maxsize)
    plumes = []
    for row in csv.DictReader(lines):
        time = datetime.fromisoformat(row["tile_date"])
        product = _PRODUCT_TIME_RE.match(row["tile"])
        plumes.append(
            UnepPlume(
                plume_id=row["id_plume"],
                source_id=row["id_source"],
                lat=float(row["lat"]),
                lon=float(row["lon"]),
                time_utc=time if time.tzinfo else time.replace(tzinfo=UTC),
                satellite=row["satellite"],
                datatake=product.group(1) if product else None,
                q_kg_h=float(row["ch4_fluxrate"]),
                q_sigma_kg_h=float(row["ch4_fluxrate_std"]),
                outline=parse_outline(row["geometry"]),
            )
        )
    return plumes


def list_sources(plumes: Sequence[UnepPlume]) -> list[UnepSource]:
    """The sources behind *plumes*, most often seen first."""
    by_source: dict[str, list[UnepPlume]] = defaultdict(list)
    for plume in plumes:
        by_source[plume.source_id].append(plume)
    sources = []
    for source_id, seen in by_source.items():
        times = [p.time_utc for p in seen]
        sources.append(
            UnepSource(
                source_id=source_id,
                lat=seen[0].lat,
                lon=seen[0].lon,
                n_plumes=len(seen),
                first=min(times),
                last=max(times),
                last_sentinel2=max((p.time_utc for p in seen if p.datatake), default=None),
                q_median_kg_h=median(p.q_kg_h for p in seen),
            )
        )
    return sorted(sources, key=lambda s: (-s.n_plumes, s.source_id))


def same_image_plumes(
    plumes: Sequence[UnepPlume], scene_id: str, grid: GridSpec
) -> list[UnepPlume]:
    """Plumes UNEP published for the very image *scene_id*, with their source inside *grid*.

    The same datatake, not the same day: neighbouring tiles of one overpass show the same
    plume, while two days would compare two different emissions.
    """
    scene = _SCENE_TIME_RE.match(scene_id)
    if scene is None:
        return []
    east = grid.x0 + grid.width * grid.xscale
    south = grid.y0 - grid.height * grid.yscale
    return [
        p
        for p in plumes
        if p.datatake == scene.group(1) and grid.x0 <= p.lon <= east and south <= p.lat <= grid.y0
    ]


def outline_overlap(
    mask: NDArray[np.bool_], grid: GridSpec, outline: Outline
) -> tuple[float, float]:
    """``(share of our mask inside the outline, share of the outline our mask covers)``."""
    # all_touched: an outline narrower than a pixel must not vanish.
    inside = rasterize(
        [{"type": "Polygon", "coordinates": [ring]} for ring in outline],
        out_shape=mask.shape,
        transform=Affine(*grid.affine),
        all_touched=True,
    ).astype(bool)
    shared = int((mask & inside).sum())
    return shared / max(int(mask.sum()), 1), shared / max(int(inside.sum()), 1)
