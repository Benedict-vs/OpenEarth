"""ML tier scan — an onnxruntime U-Net that proposes candidate scenes for review.

Serves the model trained in ``packages/ml`` via **onnxruntime only** (never torch).
The session + manifest load lazily, so ``create_app()`` stays model-free at
creation and a missing model file is a ``503`` at submit — not an import error.
ML detections are written **off-loop** (own Session, worker thread) exactly like
the physics analyze runner, and carry **single-pass Q** (no MC → ``q_sigma`` null)
so they are magnitude-comparable in the same feed. The model is a candidate ranker
feeding human review — never an autonomous detector.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import numpy as np
from fastapi import HTTPException
from numpy.typing import NDArray

from openearth.errors import RetrievalError
from openearth.methane.channels import (
    ChannelStats,
    build_channels,
    candidates_from_prob,
    normalize,
    pad_to_multiple,
    unpad,
)
from openearth.methane.conversion import (
    delta_omega_to_xch4_ppb,
    invert_fractional_signal,
    load_lut,
)
from openearth.methane.ime import emission_over_mask
from openearth.methane.plume import mask_outline_geojson
from openearth.methane.retrieval import RetrievalChip, fetch_chip
from openearth.methane.scenes import (
    S2Scene,
    dedupe_overpasses,
    list_scenes,
    pick_reference,
)
from openearth.methane.wind import GLOBAL_ERA5_HOURLY_ID, sample_wind_at
from openearth_api.models import Detection, utcnow_iso
from openearth_api.schemas import JobCreated, MlScanRequest, MlStatusOut
from openearth_api.services.methane_detections import (
    derive_physics_agreement,
    grid_json,
    insert_detection,
    overlay_bounds,
    write_arrays,
)
from openearth_api.services.methane_sites import resolve_chip_bbox

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from openearth.geometry import BBox
    from openearth.methane.ime import EmissionEstimate
    from openearth.settings import Settings
    from openearth_api.jobs import JobContext, JobManager

# Spacecraft whose images the scan reads, as target and as reference. The retrieval covers
# Sentinel-2C as well, but the model has only ever been checked on these two.
SCAN_SPACECRAFT = frozenset({"Sentinel-2A", "Sentinel-2B"})

# Nominal 10 m wind σ (m/s): recorded on the row but unused by the single-pass
# point estimate (only the MC budget, a physics-tier feature, consumes it).
_SIGMA_U10 = 1.5

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict[str, Any] = {}


def _model_paths(settings: Settings) -> tuple[Path, Path]:
    onnx = settings.ml_model_path or (settings.data_dir / "ml" / "models" / "plume_unet_v1.onnx")
    return onnx, onnx.with_suffix(".json")


def load_model(settings: Settings) -> dict[str, Any]:
    """Lazy singleton ORT session + manifest + stats. 503 if the model is absent or damaged."""
    onnx, manifest_path = _model_paths(settings)
    if not onnx.exists() or not manifest_path.exists():
        raise HTTPException(503, "ML model not installed — see docs/methane_methods.md §9")
    with _lock:
        if not _cache:
            try:
                _cache.update(_read_model(onnx, manifest_path))
            except Exception as exc:  # onnxruntime's own errors share no narrower base
                logger.warning("The ML model or its manifest is unreadable: %r", exc)
                raise HTTPException(
                    503, f"The ML model or its manifest is unreadable: {exc!r}"
                ) from exc
    return _cache


def _read_model(onnx: Path, manifest_path: Path) -> dict[str, Any]:
    import onnxruntime as ort

    manifest = json.loads(manifest_path.read_text())
    missing = {"model_version", "threshold", "min_px", "channel_stats"} - manifest.keys()
    if missing:
        raise ValueError(f"manifest without {sorted(missing)}")
    cs = manifest["channel_stats"]
    latency = manifest.get("latency_ms_p50")
    return {
        "session": ort.InferenceSession(str(onnx), providers=["CPUExecutionProvider"]),
        # Converted here, so that a wrong type fails now and not in the middle of a scan.
        "manifest": {
            "model_version": str(manifest["model_version"]),
            "threshold": float(manifest["threshold"]),
            "min_px": int(manifest["min_px"]),
            "latency_ms_p50": None if latency is None else float(latency),
        },
        "stats": ChannelStats(
            tuple(cs["channels"]),
            tuple(float(v) for v in cs["median"]),
            tuple(float(v) for v in cs["mad"]),
        ),
    }


def ml_status(settings: Settings) -> MlStatusOut:
    """Model availability — never raises (the app works with no model present)."""
    try:
        manifest = load_model(settings)["manifest"]
    except HTTPException:
        return MlStatusOut(model_loaded=False)
    return MlStatusOut(
        model_loaded=True,
        model_version=manifest["model_version"],
        latency_ms_p50=manifest["latency_ms_p50"],
    )


def _num(value: float | None) -> float | None:
    return None if value is None or not np.isfinite(value) else float(value)


def _forward(session: Any, x_hw5: NDArray[np.float32]) -> NDArray[np.float32]:
    """Serve path: pad → NCHW → ORT logits → sigmoid → unpad to native size."""
    padded, spec = pad_to_multiple(x_hw5)
    nchw = np.ascontiguousarray(padded.transpose(2, 0, 1)[None]).astype(np.float32)
    logits = session.run(None, {session.get_inputs()[0].name: nchw})[0]
    prob = 1.0 / (1.0 + np.exp(-logits[0, 0]))
    return unpad(prob.astype(np.float32), spec)


@dataclass(frozen=True)
class _Candidate:
    """A scene on which the model proposes at least one plume."""

    scene: S2Scene
    reference: S2Scene
    target: RetrievalChip
    prob: NDArray[np.float32]
    mask: NDArray[np.bool_]
    score: float
    n_candidates: int
    delta_r: NDArray[np.float64]
    delta_omega: NDArray[np.float64]
    xch4: NDArray[np.float64]
    emission: EmissionEstimate


def _scan_scene(
    scene: S2Scene, ref_pool: list[S2Scene], bbox: BBox, model: dict[str, Any]
) -> _Candidate | None:
    """Run the model on one scene; None without a reference or a candidate."""
    # The ML scan stays on a SINGLE reference deliberately: the model was trained
    # against single-reference channels (Phase 7 aligned the serve pool to
    # training), so a composite reference would break channel parity. The
    # composite mode is a physics-analyze option only — do not thread it here.
    if scene.spacecraft not in SCAN_SPACECRAFT:
        raise RetrievalError(
            f"Scene {scene.scene_id!r} is from {scene.spacecraft}, which the ML scan does not "
            "support yet. An analysis of the single scene does."
        )
    reference = pick_reference(scene, [s for s in ref_pool if s.spacecraft in SCAN_SPACECRAFT])
    if reference is None:
        return None
    target = fetch_chip(scene, bbox)
    ref_chip = fetch_chip(reference, bbox)
    raw = build_channels(target, ref_chip)  # (H, W, 5); channel 0 = mbmp ΔR
    prob = _forward(model["session"], normalize(raw, model["stats"]))
    manifest = model["manifest"]
    cands = candidates_from_prob(
        prob, threshold=manifest["threshold"], min_px=manifest["min_px"], grid=target.grid
    )
    if not cands:
        return None
    mask = np.zeros(prob.shape, dtype=bool)
    for c in cands:
        mask |= c.mask

    # Single-pass Q over the ML footprint (no MC).
    delta_r = raw[..., 0].astype(np.float64)
    delta_omega = invert_fractional_signal(delta_r, load_lut(), scene.spacecraft, scene.amf)
    xch4 = np.asarray(delta_omega_to_xch4_ppb(delta_omega), dtype=np.float64)
    wind = sample_wind_at(bbox, scene.time, fallback_collection_id=GLOBAL_ERA5_HOURLY_ID)
    return _Candidate(
        scene=scene,
        reference=reference,
        target=target,
        prob=prob,
        mask=mask,
        score=max(c.max_prob for c in cands),
        n_candidates=len(cands),
        delta_r=delta_r,
        delta_omega=delta_omega,
        xch4=xch4,
        emission=emission_over_mask(delta_omega, target.grid, mask, wind, _SIGMA_U10),
    )


def _persist_candidate(
    engine: Engine, settings: Settings, site_id: int, model_version: str, cand: _Candidate
) -> str:
    """Write the npz artifact then the detection row (own Session, worker thread)."""
    det_id = uuid4().hex
    scene, target, mask, emission = cand.scene, cand.target, cand.mask, cand.emission
    mask_geojson = json.dumps(mask_outline_geojson(mask, target.grid))
    result_json = {
        "score": round(float(cand.score), 4),
        "model_version": model_version,
        "n_candidates": cand.n_candidates,
        # Scan-time snapshot of physics agreement (historical). Display uses the
        # read-time-derived DetectionOut.physics_agreement, so old rows stay correct.
        "disagreement": derive_physics_agreement(engine, site_id, scene.scene_id, mask_geojson),
        # A footprint whose IME is net negative is a ΔΩ deficit, not an enhancement:
        # keep the honest number but say so (the training label gate rejects these).
        "flags": ["net_negative_ime"] if (emission.q_kg_h or 0.0) < 0.0 else [],
        "review": "ML candidate — requires review; not an autonomous detection.",
        # Grid corners so the detail's overlay places on the map and the
        # validation cross-match can locate the candidate (same key physics writes).
        "overlay_bounds": overlay_bounds(target.grid),
    }
    now = utcnow_iso()
    row = Detection(
        id=det_id,
        site_id=site_id,
        source="ml",
        status="candidate",
        method="ml_unet",
        scene_id=scene.scene_id,
        scene_time_utc=scene.time.isoformat(),
        ref_scene_id=cand.reference.scene_id,
        q_kg_h=_num(emission.q_kg_h),
        q_sigma_kg_h=None,  # single-pass: no uncertainty budget
        xch4_max_ppb=_num(float(np.nanmax(cand.xch4[mask])) if mask.any() else None),
        ime_kg=_num(emission.ime_kg),
        u10_ms=_num(emission.u10_ms),
        wind_from_deg=_num(emission.wind_from_deg),
        params_json=json.dumps({"model_version": model_version}),
        result_json=json.dumps(result_json),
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
        delta_r=cand.delta_r.astype(np.float32),
        delta_omega=cand.delta_omega.astype(np.float32),
        xch4_ppb=cand.xch4.astype(np.float32),
        mask=mask.astype(np.uint8),
        prob=cand.prob.astype(np.float32),
        rgb=np.stack([target.bands[b] for b in ("B4", "B3", "B2")], axis=-1).astype(np.float32),
        grid=grid_json(target.grid),
    )
    insert_detection(engine, settings, row)
    return det_id


async def submit_ml_scan(
    req: MlScanRequest, jobs: JobManager, engine: Engine, settings: Settings
) -> JobCreated:
    """Validate the site + model, then submit the ``methane_ml_scan`` job."""
    bbox = resolve_chip_bbox(engine, req.site_id, req.roi)  # 404 if the site is unknown
    load_model(settings)  # 503 at submit if the model is not installed

    def runner(ctx: JobContext) -> dict[str, Any]:
        return _run_scan(ctx, req, bbox, engine, settings)

    job_id = await jobs.submit("methane_ml_scan", req.model_dump(mode="json"), runner)
    return JobCreated(job_id=job_id)


def _run_scan(
    ctx: JobContext, req: MlScanRequest, bbox: BBox, engine: Engine, settings: Settings
) -> dict[str, Any]:
    """The job (worker thread): scan every overpass, store each scene with a candidate."""
    model = load_model(settings)
    # Near a UTM-zone edge each acquisition is listed once per MGRS tile; scan
    # it once (duplicates gave two candidates — and two different Qs — per pass).
    targets = dedupe_overpasses(list_scenes(bbox, req.start, req.end), prefer_tile=None)
    if req.max_scenes:
        targets = targets[: req.max_scenes]
    # Reference candidate pool matches the training exporter's ±150-day / cloud-60
    # environment (fix 11 / Tier 2 F6), NOT the user's scan window — short windows
    # otherwise gave short-Δt/fewer-candidate references than the model trained on.
    ref_pool = list_scenes(
        bbox,
        req.start - timedelta(days=150),
        req.end + timedelta(days=150),
        max_cloud=60.0,
    )
    det_ids: list[str] = []
    failed: list[dict[str, str]] = []
    last_error: Exception | None = None
    for i, scene in enumerate(targets):
        if ctx.cancelled.is_set():
            break
        # One bad scene (EE quota, a broken chip) must not fail the scan and
        # strand the rows already written — they would land in the feed with
        # no ids returned. Failures are reported alongside the hits.
        try:
            cand = _scan_scene(scene, ref_pool, bbox, model)
            if cand is not None:
                version = model["manifest"]["model_version"]
                det_ids.append(_persist_candidate(engine, settings, req.site_id, version, cand))
        except Exception as exc:
            failed.append({"scene_id": scene.scene_id, "error": str(exc)})
            last_error = exc
        cand = None  # free this scene's arrays before the next one is fetched
        label = f"scanned {i + 1}/{len(targets)}, {len(det_ids)} hit(s)"
        if failed:
            label += f", {len(failed)} failed"
        ctx.progress(i + 1, len(targets), label)
    # Every scene failing is an outage, not a partial result — fail loudly.
    if last_error is not None and len(failed) == len(targets):
        raise last_error
    return {"detection_ids": det_ids, "failed_scenes": failed}
