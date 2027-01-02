"""Stored detections: insertion, the feed, detail and edits, overlay and arrays.

Rows come from the physics analyze job and the ML scan; both write from their
worker thread through :func:`insert_detection`.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
from fastapi import HTTPException
from sqlmodel import Session, select

from openearth.methane.plume import mask_centroid, outlines_overlap
from openearth_api.cache import cache_key
from openearth_api.models import Detection, Site, utcnow_iso
from openearth_api.schemas import DetectionDetailOut, DetectionOut, DetectionPatch
from openearth_api.services.methane_render import render_overlay_png

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import diskcache
    from sqlalchemy import Engine

    from openearth.ee.pixels import GridSpec
    from openearth.settings import Settings


def grid_json(grid: GridSpec) -> str:
    """The grid as stored in the ``.npz``; ``GridSpec(**json.loads(...))`` reads it back."""
    return json.dumps(dataclasses.asdict(grid))


def write_arrays(settings: Settings, det_id: str, **arrays: Any) -> str:
    """Write a detection's ``.npz`` (via a temp file) and return its ``array_path``."""
    array_path = f"detections/{det_id}.npz"
    path = settings.data_dir / array_path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("wb") as fh:
            np.savez_compressed(fh, **arrays)
        tmp.rename(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return array_path


def overlay_bounds(grid: GridSpec) -> list[list[float]]:
    west, north = grid.x0, grid.y0
    east = grid.x0 + grid.width * grid.xscale
    south = grid.y0 - grid.height * grid.yscale
    return [[west, north], [east, north], [east, south], [west, south]]


def insert_detection(engine: Engine, settings: Settings, row: Detection) -> None:
    """Insert a runner-written detection row (physics analyze and ML scan).

    A site deleted while its job ran must not leave a dangling ``site_id`` — the
    same id-reuse hazard ``delete_site`` guards against — so the row is
    stored unlinked instead of failing the job and losing the finished result.
    If the insert fails, the row's ``.npz`` goes too: nothing would ever delete it.
    """
    array_path = row.array_path
    try:
        with Session(engine) as session:
            if row.site_id is not None and session.get(Site, row.site_id) is None:
                row.site_id = None
            session.add(row)
            session.commit()
    except BaseException:
        (settings.data_dir / array_path).unlink(missing_ok=True)
        raise


def require_detection(session: Session, det_id: str) -> Detection:
    row = session.get(Detection, det_id)
    if row is None:
        raise HTTPException(404, f"No detection {det_id!r}.")
    return row


def detection_center(row: Detection) -> tuple[float, float]:
    """(lat, lon) a coincidence match measures from: the plume itself.

    The area-weighted centroid of the stored plume mask; only a maskless row
    (no plume) falls back to the chip centre from its overlay bounds. Matching
    from the chip centre missed real coincidences — on 15 of 43 stored physics
    detections the plume sits > 5 km (the EMIT radius) from the chip centre.
    """
    if row.mask_geojson:
        centroid = mask_centroid(json.loads(row.mask_geojson))
        if centroid is not None:
            return centroid
    bounds = json.loads(row.result_json).get("overlay_bounds")
    if not bounds:
        raise HTTPException(422, "Detection has no geometry to validate against.")
    lons = [c[0] for c in bounds]
    lats = [c[1] for c in bounds]
    return (sum(lats) / len(lats), sum(lons) / len(lons))


# ── Physics agreement of ML rows ──


class _MlMark(NamedTuple):
    """What an ML row is compared on; also given before the row exists."""

    site_id: int | None
    scene_id: str
    mask_geojson: str | None


def _physics_has_nonempty_plume(result_json: str) -> bool:
    """A physics detection that actually found a plume (fix 8).

    ``persist_detection`` writes a row unconditionally — a no-plume run still
    lands (flags ``["no_plume"]``, empty mask). So "physics agrees" must mean a
    physics row with an actual footprint, not merely a row's existence.
    """
    parsed = json.loads(result_json)
    flags = parsed.get("flags", [])
    if isinstance(flags, list) and "no_plume" in flags:
        return False
    plume = parsed.get("plume") or {}
    n_px = plume.get("n_pixels", 0)
    return isinstance(n_px, int | float) and n_px > 0


def _physics_agreements(session: Session, marks: Sequence[_MlMark]) -> list[str]:
    """Read-time ML↔physics agreement of each ML mark, one batched query.

    ``agree``: a physics run of the same site and scene marks some of the same ground.
    ``physics_elsewhere``: it marks another place. ``physics_no_plume``: it found nothing.
    ``physics_not_run``: there is none. That physics marks *anything* that day says nothing
    about the ML mark (methods §8.8), so the places are compared.
    """
    if not marks:
        return []
    rows = session.exec(
        select(Detection).where(
            Detection.source == "physics",
            Detection.scene_id.in_({m.scene_id for m in marks}),  # type: ignore[attr-defined]
        )
    ).all()
    outlines: dict[tuple[int | None, str], list[dict[str, Any]]] = {}
    for r in rows:
        found = outlines.setdefault((r.site_id, r.scene_id), [])
        if r.mask_geojson and _physics_has_nonempty_plume(r.result_json):
            found.append(json.loads(r.mask_geojson))
    return [_agreement_of(m, outlines.get((m.site_id, m.scene_id))) for m in marks]


def _agreement_of(mark: _MlMark, outlines: Sequence[dict[str, Any]] | None) -> str:
    """*outlines*: what the physics runs of that scene marked, None without a run."""
    if outlines is None:
        return "physics_not_run"
    if not outlines:
        return "physics_no_plume"
    own = json.loads(mark.mask_geojson) if mark.mask_geojson else None
    return "agree" if any(outlines_overlap(own, o) for o in outlines) else "physics_elsewhere"


def derive_physics_agreement(
    engine: Engine, site_id: int | None, scene_id: str, mask_geojson: str | None
) -> str:
    """Physics agreement of one ML mark (the scan-time historical snapshot)."""
    with Session(engine) as session:
        return _physics_agreements(session, [_MlMark(site_id, scene_id, mask_geojson)])[0]


# ── Feed + detail ──


# Flags an earlier version stored that the app no longer shows, because they failed the test
# on UNEP's images (methods §8.5 and §8.8). The row keeps them.
_RETIRED_FLAGS = frozenset(
    {
        "possible_plume",
        "clipped_inversion",
        "cloudy_chip",
        "cross_tile_reference",
        "different_orbit_reference",
        "flare_lit_reference",  # the counts and the distance are in the result
        "flare_lit_target",
        "nan_in_mask",
        "not_b12_dimming",
        "source_linked_mask",
        "unstable_mask",
    }
)
_CONTAMINATION_FLAG = "possible_reference_contamination"


def _stored_flags(result: dict[str, Any]) -> list[str]:
    flags = result.get("flags", [])
    return flags if isinstance(flags, list) else []


def _contamination_is_about_the_mark(row: Detection, result: dict[str, Any]) -> bool:
    """Whether the stored contamination flag says that the marked spot stands out on both days.

    Since ALGO 16 it is raised only then. Before, it was also raised at a given source, where
    it says nothing, and without any mark. Before ALGO 8, whose results are the first with
    ``surface_change``, a blob anywhere in the reference was enough.
    """
    flags = _stored_flags(result)
    given_source = json.loads(row.params_json).get("source_lonlat") is not None
    source_used = given_source and "source_outside_chip" not in flags
    return not source_used and "no_plume" not in flags and "surface_change" in result


def _flags_of(row: Detection) -> list[str]:
    result = json.loads(row.result_json)
    hidden = _RETIRED_FLAGS
    if not _contamination_is_about_the_mark(row, result):
        hidden = hidden | {_CONTAMINATION_FLAG}
    return [f for f in _stored_flags(result) if f not in hidden]


def _score_of(result_json: str) -> float | None:
    score = json.loads(result_json).get("score")
    return float(score) if isinstance(score, int | float) else None


def _emit_matches_of(emit_json: str | None) -> int | None:
    """Match count for the feed chip. None (never checked) is distinct from 0 (checked, none)."""
    if emit_json is None:
        return None
    matches = json.loads(emit_json).get("matches", [])
    return len(matches) if isinstance(matches, list) else 0


def _detection_out(row: Detection, physics_agreement: str | None = None) -> DetectionOut:
    return DetectionOut(
        id=row.id,
        site_id=row.site_id,
        source=row.source,
        status=row.status,  # type: ignore[arg-type]
        method=row.method,
        scene_id=row.scene_id,
        scene_time_utc=row.scene_time_utc,
        q_kg_h=row.q_kg_h,
        q_sigma_kg_h=row.q_sigma_kg_h,
        rate_range=json.loads(row.result_json).get("rate_range"),
        xch4_max_ppb=row.xch4_max_ppb,
        u10_ms=row.u10_ms,
        wind_from_deg=row.wind_from_deg,
        score=_score_of(row.result_json),
        emit_matches=_emit_matches_of(row.emit_json),
        flags=_flags_of(row),
        physics_agreement=physics_agreement,  # type: ignore[arg-type]
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_detections(
    engine: Engine,
    site_id: int | None,
    status: str | None,
    source: str | None,
    limit: int,
    offset: int,
) -> list[DetectionOut]:
    with Session(engine) as session:
        query = select(Detection)
        if site_id is not None:
            query = query.where(Detection.site_id == site_id)
        if status is not None:
            query = query.where(Detection.status == status)
        if source is not None:
            query = query.where(Detection.source == source)
        query = query.order_by(Detection.created_at.desc()).limit(limit).offset(offset)  # type: ignore[attr-defined]
        rows = session.exec(query).all()
        agreement = _agreements_by_id(session, rows)
        return [_detection_out(r, agreement.get(r.id)) for r in rows]


def _agreements_by_id(session: Session, rows: Sequence[Detection]) -> dict[str, str]:
    """Physics agreement of the ML rows among *rows*, by row id."""
    ml = [r for r in rows if r.source == "ml"]
    marks = [_MlMark(r.site_id, r.scene_id, r.mask_geojson) for r in ml]
    states = _physics_agreements(session, marks)
    return {r.id: state for r, state in zip(ml, states, strict=True)}


def get_detection_detail(engine: Engine, det_id: str) -> DetectionDetailOut:
    with Session(engine) as session:
        row = require_detection(session, det_id)
        result = json.loads(row.result_json)
        if "flags" in result:
            # Rows from before ALGO 16 hold these two facts only as flags.
            stored = _stored_flags(result)
            result["flags"] = _flags_of(row)  # same list as the row's own `flags`
            result.setdefault("reference_other_orbit", "different_orbit_reference" in stored)
            result.setdefault("reference_other_tile", "cross_tile_reference" in stored)
        agreement = _agreements_by_id(session, [row]).get(row.id)
        return DetectionDetailOut(
            **_detection_out(row, agreement).model_dump(),
            reference_scene_id=row.ref_scene_id,
            ime_kg=row.ime_kg,
            notes=row.notes,
            result=result,
            params=json.loads(row.params_json),
            mask_geojson=json.loads(row.mask_geojson) if row.mask_geojson else None,
            overlay_bounds=result.get("overlay_bounds"),
            validation=json.loads(row.validation_json) if row.validation_json else None,
            emit_json=json.loads(row.emit_json) if row.emit_json else None,
        )


def patch_detection(engine: Engine, det_id: str, body: DetectionPatch) -> DetectionDetailOut:
    fields = body.model_dump(exclude_unset=True)
    with Session(engine) as session:
        row = require_detection(session, det_id)
        if "status" in fields and fields["status"] is not None:
            row.status = fields["status"]
        if "notes" in fields:
            row.notes = body.notes
        if "verdict" in fields:
            prior = json.loads(row.validation_json) if row.validation_json else {}
            if body.verdict is not None:
                row.validation_json = json.dumps(
                    {
                        "verdict": body.verdict,
                        "matched_event_ids": prior.get("matched_event_ids", []),
                        "set_by": "human",
                        "validated_at": utcnow_iso(),
                    }
                )
            elif prior.get("set_by") == "human":
                row.validation_json = None  # clearing the human verdict → "not validated"
        row.updated_at = utcnow_iso()
        session.add(row)
        session.commit()
    return get_detection_detail(engine, det_id)


def delete_detection(engine: Engine, settings: Settings, det_id: str) -> None:
    with Session(engine) as session:
        row = require_detection(session, det_id)
        array_path = settings.data_dir / row.array_path
        session.delete(row)
        session.commit()
    array_path.unlink(missing_ok=True)


# ── Artifacts ──


def detection_array_path(engine: Engine, settings: Settings, det_id: str) -> Path:
    with Session(engine) as session:
        row = require_detection(session, det_id)
        path = settings.data_dir / row.array_path
    if not path.exists():
        raise HTTPException(410, "The detection array was removed; re-run the analysis.")
    return path


def overlay_png(
    engine: Engine,
    settings: Settings,
    cache: diskcache.Cache,
    det_id: str,
    vmin: float | None,
    vmax: float | None,
) -> bytes:
    """Render (and cache) the detection's overlay PNG. Recomputable → evictable."""
    path = detection_array_path(engine, settings, det_id)
    key = cache_key("methane_overlay", id=det_id, vmin=vmin, vmax=vmax)
    cached = cache.get(key)
    if cached is not None:
        return bytes(cached)
    png = render_overlay_png(path, vmin, vmax)
    cache.set(key, png)
    return png
