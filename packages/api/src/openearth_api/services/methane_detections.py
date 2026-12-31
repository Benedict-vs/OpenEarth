"""Stored detections: insertion, the feed, detail and edits, overlay and arrays.

Rows come from the physics analyze job and the ML scan; both write from their
worker thread through :func:`insert_detection`.
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

import numpy as np
from fastapi import HTTPException
from sqlmodel import Session, select

from openearth.methane.plume import mask_centroid
from openearth_api.cache import cache_key
from openearth_api.models import Detection, Site, utcnow_iso
from openearth_api.schemas import DetectionDetailOut, DetectionOut, DetectionPatch
from openearth_api.services.methane_render import render_overlay_png
from openearth_api.services.noise_floor import ReferenceMode, load_floor, resolve_floor

if TYPE_CHECKING:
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


def _physics_agreement_for_pairs(
    session: Session, pairs: set[tuple[int | None, str]]
) -> dict[tuple[int | None, str], str]:
    """Read-time ML↔physics agreement per (site, scene) pair, one batched query.

    ``agree`` — a physics row for the same site+scene has a non-empty plume;
    ``physics_no_plume`` — physics ran but found nothing; ``physics_not_run`` —
    no physics row exists. Derived live so existing ML rows read correctly with
    no data migration (fix 8 / Tier 2 F5). Agreement is row-level (same scene),
    not geometric — comparing plume footprints for overlap is a later refinement.
    """
    if not pairs:
        return {}
    scene_ids = {scene for _, scene in pairs}
    rows = session.exec(
        select(Detection).where(
            Detection.source == "physics",
            Detection.scene_id.in_(scene_ids),  # type: ignore[attr-defined]
        )
    ).all()
    has_plume: dict[tuple[int | None, str], bool] = {}
    for r in rows:
        key = (r.site_id, r.scene_id)
        has_plume[key] = has_plume.get(key, False) or _physics_has_nonempty_plume(r.result_json)
    result: dict[tuple[int | None, str], str] = {}
    for pair in pairs:
        if pair not in has_plume:
            result[pair] = "physics_not_run"
        else:
            result[pair] = "agree" if has_plume[pair] else "physics_no_plume"
    return result


def derive_physics_agreement(engine: Engine, site_id: int | None, scene_id: str) -> str:
    """Single-pair physics-agreement state (the scan-time historical snapshot)."""
    with Session(engine) as session:
        pair = (site_id, scene_id)
        return _physics_agreement_for_pairs(session, {pair})[pair]


# ── Feed + detail ──


# Flags an earlier version stored that the app no longer shows. The row keeps them.
_RETIRED_FLAGS = frozenset({"possible_plume"})  # removed until it passes a test (methods §8.5)


def _flags_of(result_json: str) -> list[str]:
    flags = json.loads(result_json).get("flags", [])
    return [f for f in flags if f not in _RETIRED_FLAGS] if isinstance(flags, list) else []


def _reference_mode_of(result_json: str) -> ReferenceMode:
    """The reference the row was made with. Rows without the field predate the composite
    or come from the ML scan, which always uses one scene."""
    mode = json.loads(result_json).get("reference_mode")
    return "composite" if mode == "composite" else "single"


def _score_of(result_json: str) -> float | None:
    score = json.loads(result_json).get("score")
    return float(score) if isinstance(score, int | float) else None


def _emit_matches_of(emit_json: str | None) -> int | None:
    """Match count for the feed chip. None (never checked) is distinct from 0 (checked, none)."""
    if emit_json is None:
        return None
    matches = json.loads(emit_json).get("matches", [])
    return len(matches) if isinstance(matches, list) else 0


def _site_names(session: Session, site_ids: set[int]) -> dict[int, str]:
    """Batched site_id → noise-floor key for read-time resolution (fix 1).

    The rename-proof ``floor_key`` (migration 7), never the editable name.
    """
    if not site_ids:
        return {}
    rows = session.exec(select(Site).where(Site.id.in_(site_ids))).all()  # type: ignore[union-attr]
    return {s.id: s.floor_key for s in rows if s.id is not None and s.floor_key is not None}


def _floor_name(names: dict[int, str], site_id: int | None) -> str | None:
    """Site name for a (possibly None/custom) site_id — None → global floor."""
    return names.get(site_id) if site_id is not None else None


def _detection_out(
    row: Detection,
    physics_agreement: str | None = None,
    floor_ctx: tuple[float | None, str | None, bool] = (None, None, False),
) -> DetectionOut:
    floor_kg_h, floor_source, below = floor_ctx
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
        xch4_max_ppb=row.xch4_max_ppb,
        u10_ms=row.u10_ms,
        wind_from_deg=row.wind_from_deg,
        score=_score_of(row.result_json),
        emit_matches=_emit_matches_of(row.emit_json),
        flags=_flags_of(row.result_json),
        physics_agreement=physics_agreement,  # type: ignore[arg-type]
        noise_floor_kg_h=floor_kg_h,
        floor_source=floor_source,  # type: ignore[arg-type]
        below_noise_floor=below,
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
        # One grouped query derives physics agreement for the page's ML rows.
        agreement = _physics_agreement_for_pairs(
            session, {(r.site_id, r.scene_id) for r in rows if r.source == "ml"}
        )
        # Read-time noise-floor context for every row (physics + ML): one Site lookup.
        names = _site_names(session, {r.site_id for r in rows if r.site_id is not None})
        return [
            _detection_out(
                r,
                agreement.get((r.site_id, r.scene_id)) if r.source == "ml" else None,
                resolve_floor(
                    load_floor(_reference_mode_of(r.result_json)),
                    _floor_name(names, r.site_id),
                    r.q_kg_h,
                ),
            )
            for r in rows
        ]


def get_detection_detail(engine: Engine, det_id: str) -> DetectionDetailOut:
    with Session(engine) as session:
        row = require_detection(session, det_id)
        result = json.loads(row.result_json)
        if "flags" in result:
            result["flags"] = _flags_of(row.result_json)  # same list as the row's own `flags`
        agreement = (
            _physics_agreement_for_pairs(session, {(row.site_id, row.scene_id)}).get(
                (row.site_id, row.scene_id)
            )
            if row.source == "ml"
            else None
        )
        names = _site_names(session, {row.site_id} if row.site_id is not None else set())
        floor = load_floor(_reference_mode_of(row.result_json))
        floor_ctx = resolve_floor(floor, _floor_name(names, row.site_id), row.q_kg_h)
        return DetectionDetailOut(
            **_detection_out(row, agreement, floor_ctx).model_dump(),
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
