"""The ``methane_analyze`` job: run the retrieval and store its detection.

``analyze`` is imported by name so offline tests fake it at this module level.
The runner writes its own ``detections`` row from the worker thread via a fresh
short-lived ``Session`` (WAL + busy_timeout handle the concurrency) — the
manager-owned ``jobs`` table stays event-loop-only, but a completed detection's
natural owner is its runner.
"""

from __future__ import annotations

import dataclasses
import json
import math
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import numpy as np

from openearth.methane.conversion import load_lut
from openearth.methane.detect import analyze
from openearth.methane.ime import McParams
from openearth.methane.plume import mask_outline_geojson
from openearth.methane.scenes import mgrs_tile
from openearth_api.models import Detection, utcnow_iso
from openearth_api.schemas import AnalyzeRequest, JobCreated
from openearth_api.services.methane_detections import (
    grid_json,
    insert_detection,
    overlay_bounds,
    write_arrays,
)
from openearth_api.services.methane_sites import resolve_chip_bbox

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy import Engine

    from openearth.methane.detect import DetectionResult
    from openearth.methane.scenes import S2Scene
    from openearth.settings import Settings
    from openearth_api.jobs import JobContext, JobManager


# ── NaN-safe JSON helpers ──


def _num(value: float | None) -> float | None:
    """Coerce a possibly-NaN float to a JSON-safe float or None."""
    if value is None:
        return None
    f = float(value)
    return None if math.isnan(f) else f


def _clean(obj: Any) -> Any:
    """Recursively replace NaN/inf floats with None (FastAPI emits invalid JSON otherwise)."""
    if isinstance(obj, float):
        return None if not math.isfinite(obj) else obj
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


# ── Persistence ──


def _xch4_max(result: DetectionResult) -> float | None:
    values = result.xch4_ppb[result.plume.mask] if result.plume.n_pixels > 0 else result.xch4_ppb
    finite = values[np.isfinite(values)]
    return float(finite.max()) if finite.size else None


def _mask_domain(result: DetectionResult) -> str:
    """The field the footprint was drawn on.

    Since ALGO 19 a mark at the source is always the source test's own, where that test could
    be asked: it is drawn on the cleaned signal. Every other footprint comes from the mask rule."""
    if result.source_score is not None and result.plume.source_hit:
        return "source_signal"
    return "frozen_lut_delta_omega"


def _result_payload(result: DetectionResult, xch4_max: float | None) -> dict[str, Any]:
    em = result.emission
    quality = result.reference_quality
    return _clean(
        {
            "method": result.method,
            "flags": result.flags,
            "source_distance_m": result.source_distance_m,
            "surface_change": result.surface_change,
            "percentiles": em.percentiles,
            # Where UNEP's rate is expected, given ours (ALGO 20). Only for a plume that the
            # source test outlined; the percentiles above are the Monte Carlo's own.
            "rate_range": dataclasses.asdict(result.rate_range) if result.rate_range else None,
            "histogram": em.histogram,
            "calibration": result.calibration,
            "ime_kg": em.ime_kg,
            "l_m": em.l_m,
            "u_eff_ms": em.u_eff_ms,
            "u10_ms": em.u10_ms,
            "sigma_u10_ms": em.sigma_u10_ms,
            "wind_from_deg": em.wind_from_deg,
            "xch4_max_ppb": xch4_max,
            "n_mc": em.n_mc,
            # The mask rule thresholds the FROZEN mask-LUT ΔΩ (invariant to reporting-LUT
            # recalibration), the source test its cleaned signal. Either way the mask σ and the
            # reporting-ΔΩ noise σ are distinct populations and must not be conflated.
            "mask_domain": _mask_domain(result),
            "sigma_mask": result.plume.sigma,
            "sigma_noise_delta_omega": em.sigma_noise_delta_omega,
            "plume": {
                "n_pixels": result.plume.n_pixels,
                "area_m2": result.plume.area_m2,
                "k_sigma": result.plume.k_sigma,
                "sigma": result.plume.sigma,
            },
            # Phase 7 diagnostics (fixes 3, 4c): per-pass in-mask reporting-LUT edge
            # fractions and the mask pixel count at each MC k. Untyped result content —
            # the Lab renders them; no schema change.
            "clip_fractions": result.clip_fractions,
            "mask_npx_by_k": em.mask_npx_by_k,
            "target_scene_id": result.target.scene_id,
            "reference_scene_id": result.reference.scene_id if result.reference else None,
            "spacecraft": result.target.spacecraft,
            "reference_spacecraft": result.reference.spacecraft if result.reference else None,
            "amf": result.target.amf,
            # Composite-reference provenance (Phase 8). reference_mode is
            # "single"/"composite"; members carries per-scene {scene_id,
            # days_from_target, amf}; the AMF spread flags a coarse median-AMF.
            "reference_mode": result.reference_mode,
            # NHI flare-hot pixel counts (Phase 9); ride result_json, no migration.
            "n_hot_target": result.n_hot_target,
            "n_hot_reference": result.n_hot_reference,
            "flare_distance_m": result.flare_distance_m,
            # Facts about the reference, for its line in the details (no reason to doubt a result).
            "reference_other_orbit": _differs(result, lambda s: s.relative_orbit),
            "reference_other_tile": _differs(result, lambda s: mgrs_tile(s.scene_id)),
            # Pixel check of the reference (ALGO 9) and the days that failed it.
            "reference_coverage": quality.coverage if quality else None,
            "reference_changed_fraction": quality.changed_fraction if quality else None,
            "skipped_references": [
                {
                    "scene_id": s.scene_id,
                    "coverage": s.coverage,
                    "changed_fraction": s.changed_fraction,
                }
                for s in result.skipped_references
            ],
            # Plume-shaped test at the source (ALGO 11): its score, and what it could have seen.
            "shape_score": result.shape.score if result.shape else None,
            "visible_q50_t_h": result.shape.q50_t_h if result.shape else None,
            "visible_q90_t_h": result.shape.q90_t_h if result.shape else None,
            # The source test (ALGO 19), which decides whether there is a plume at the source.
            "source_score": result.source_score,
            "reference_scene_ids": [m.scene_id for m in result.reference_members],
            "reference_members": [
                {
                    "scene_id": m.scene_id,
                    "days_from_target": m.days_from_target,
                    "amf": m.amf,
                }
                for m in result.reference_members
            ],
            "composite_amf_spread": result.composite_amf_spread,
            "overlay_bounds": overlay_bounds(result.grid),
            "lut_version": load_lut().version,
        }
    )


def _differs(result: DetectionResult, of: Callable[[S2Scene], object]) -> bool:
    """Whether target and reference differ in a property that both have."""
    if result.reference is None:
        return False
    pair = (of(result.target), of(result.reference))
    return None not in pair and pair[0] != pair[1]


def persist_detection(
    engine: Engine,
    settings: Settings,
    req: AnalyzeRequest,
    site_id: int | None,
    result: DetectionResult,
) -> str:
    """Write the npz artifact then the detection row (own Session, worker thread)."""
    det_id = uuid4().hex
    params = req.model_dump()
    params["mask_domain"] = _mask_domain(result)
    xch4_max = _xch4_max(result)
    mask_geojson = (
        json.dumps(mask_outline_geojson(result.plume.mask, result.grid))
        if result.plume.n_pixels > 0
        else None
    )
    now = utcnow_iso()
    row = Detection(
        id=det_id,
        site_id=site_id,
        source="physics",
        status="candidate",
        method=result.method,
        scene_id=result.target.scene_id,
        scene_time_utc=result.target.time.isoformat(),
        ref_scene_id=result.reference.scene_id if result.reference else None,
        q_kg_h=_num(result.emission.q_kg_h),
        q_sigma_kg_h=_num(result.emission.q_sigma_kg_h),
        xch4_max_ppb=_num(xch4_max),
        ime_kg=_num(result.emission.ime_kg),
        u10_ms=_num(result.emission.u10_ms),
        wind_from_deg=_num(result.emission.wind_from_deg),
        params_json=json.dumps(params, default=str),
        result_json=json.dumps(_result_payload(result, xch4_max)),
        mask_geojson=mask_geojson,
        array_path="",  # set below
        notes=None,
        validation_json=None,
        created_at=now,
        updated_at=now,
    )
    # Written last: a failure while building the row must not leave the file behind.
    row.array_path = write_arrays(
        settings,
        det_id,
        delta_r=result.delta_r.astype(np.float32),
        delta_omega=result.delta_omega.astype(np.float32),
        xch4_ppb=result.xch4_ppb.astype(np.float32),
        mask=result.plume.mask.astype(np.uint8),
        rgb=result.rgb.astype(np.float32),
        grid=grid_json(result.grid),
        lut_version=load_lut().version,
        params=json.dumps(params, default=str),
    )
    insert_detection(engine, settings, row)
    return det_id


# ── Job ──


async def submit_analyze(
    req: AnalyzeRequest, jobs: JobManager, engine: Engine, settings: Settings
) -> JobCreated:
    """Validate the request, then submit the ``methane_analyze`` job."""
    bbox = resolve_chip_bbox(engine, req.site_id, req.roi)  # 404/422 at request time
    source_lonlat = tuple(req.source_lonlat) if req.source_lonlat is not None else None

    def runner(ctx: JobContext) -> dict[str, Any]:
        result = analyze(
            bbox,
            req.target_scene_id,
            reference_scene_id=req.reference_scene_id,
            reference_mode=req.reference_mode,
            method=req.method,
            k_sigma=req.k_sigma,
            min_area_px=req.min_area_px,
            source_lonlat=source_lonlat,  # type: ignore[arg-type]
            mc=McParams(seed=req.seed),
            on_progress=lambda step, total, label: ctx.progress(step, total, label),
            cancel=ctx.cancelled,
        )
        det_id = persist_detection(engine, settings, req, req.site_id, result)
        return {"detection_id": det_id}

    params = req.model_dump()
    job_id = await jobs.submit("methane_analyze", params, runner)
    return JobCreated(job_id=job_id)
