"""The ``timelapse`` job: compile the request, render frames, encode movies.

The core render/encode entry points (``render_frames``, ``encode_movie``) are
imported by name so offline tests fake them at this module level. The runner
inserts and updates its own ``renders`` row from the worker thread via
short-lived ``Session``s (WAL + busy_timeout, detections precedent) — the
manager-owned ``jobs`` table stays event-loop-only, but a render's natural owner
is its runner.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException
from sqlmodel import Session

from openearth.geometry import BBox
from openearth.timelapse import (
    DEFAULT_DEFLICKER_STRENGTH,
    DRAFT_MAX_DIM,
    MAX_DIM_4K,
    MAX_DIM_GIF,
    AnnotationOptions,
    MovieFormat,
    PostOptions,
    compose_extra_frames,
    encode_movie,
    frame_windows,
    native_max_dim,
    plan_fps,
    render_frames,
)
from openearth.timelapse_post import GradeOptions
from openearth_api.models import Render, utcnow_iso
from openearth_api.schemas import ExtrasIn, TimelapseCreated, TimelapseRequest
from openearth_api.services.tiles import require_single_window, resolve_catalog
from openearth_api.services.timelapse_gallery import render_dir

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from openearth.settings import Settings
    from openearth_api.jobs import JobContext, JobManager

# A GIF holds every frame in RAM at encode time; cap the frame count so a long
# GIF can't blow memory (video formats stream and have no such cap).
_MAX_GIF_FRAMES = 200


def _default_title(req: TimelapseRequest) -> str:
    return f"{req.dataset} · {req.product} · {req.dates.start}→{req.dates.end}"


def _parse_tint(cloud_display: str) -> tuple[int, int, int] | None:
    """``tint:#RRGGBB`` → an (r, g, b) hole-flag colour; else ``None``."""
    if cloud_display.startswith("tint:#"):
        h = cloud_display[6:]
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return None


def _build_post_options(req: TimelapseRequest, product_is_rgb: bool) -> PostOptions:
    """Compile the request knobs to core :class:`PostOptions` (422 on the honesty wall)."""
    grade = (
        GradeOptions(
            curve=req.grade.curve,
            brightness=req.grade.brightness,
            contrast=req.grade.contrast,
            saturation=req.grade.saturation,
        )
        if req.grade is not None
        else None
    )
    post = PostOptions(
        gap_fill=req.gap_fill,
        deflicker_strength=DEFAULT_DEFLICKER_STRENGTH if req.deflicker else 0.0,
        grade=grade,
        tint_hole_color=_parse_tint(req.cloud_display),
    )
    if post.modifies_pixels() and not product_is_rgb:
        raise HTTPException(
            422,
            f"Post-processing (gap-fill / deflicker / grade / hole tint) is display-only; "
            f"{req.dataset}/{req.product} is a scientific product — use an RGB product.",
        )
    return post


@dataclass(frozen=True)
class _RenderPlan:
    """The submit-time compiled render settings (draft, native lock, pacing)."""

    max_dim: int
    fps: int
    fmt: MovieFormat
    tween: int
    extras: ExtrasIn


def _compile_plan(req: TimelapseRequest, n_windows: int) -> _RenderPlan:
    draft = req.draft
    fmt = "mp4" if draft else req.format  # draft is always a quick mp4 (decision 10)
    # Decision 9 REVERSED (2026-07-22 acceptance review): the native clamp is gone —
    # EE's getThumbURL upscales the native data smoothly and the larger frame plus a
    # decent encode simply looks better. Honesty moved to the manifest's
    # native_max_dim ("render 1080 px · native 445 px"), not to a hard cap.
    requested_dim = min(req.max_dim, DRAFT_MAX_DIM) if draft else req.max_dim
    max_dim = min(requested_dim, MAX_DIM_4K)
    if fmt == "gif":
        max_dim = min(max_dim, MAX_DIM_GIF)
    return _RenderPlan(
        max_dim=max_dim,
        fps=plan_fps(n_windows, duration_s=req.duration_s, fps=req.fps),
        fmt=fmt,
        tween=0 if draft else req.tween,
        extras=ExtrasIn() if draft else req.extras,
    )


def _encode_all(manifest: Any, out_dir: Path, plan: _RenderPlan, extras: ExtrasIn) -> int:
    """Encode the hero movie (+ cards/watermark) and any crop variants; return hero bytes."""
    frames = manifest.frame_paths
    card_hold = max(1, round(plan.fps * 1.5))
    has_overlays = bool(extras.title_card or extras.end_card or extras.watermark)
    main = out_dir / f"movie.{plan.fmt}"

    if has_overlays:
        work = out_dir / ".extras_main"
        eff = compose_extra_frames(
            frames,
            work,
            watermark=extras.watermark,
            title_card=extras.title_card,
            end_card=extras.end_card,
            card_hold=card_hold,
        )
        encode_movie(eff, main, fmt=plan.fmt, fps=plan.fps, tween=plan.tween)
        shutil.rmtree(work, ignore_errors=True)
    else:
        encode_movie(frames, main, fmt=plan.fmt, fps=plan.fps, tween=plan.tween)

    for crop in extras.crops:
        safe = crop.replace(":", "_")
        work = out_dir / f".extras_{safe}"
        eff = compose_extra_frames(
            frames,
            work,
            crop=crop,
            watermark=extras.watermark,
            title_card=extras.title_card,
            end_card=extras.end_card,
            card_hold=card_hold,
        )
        encode_movie(
            eff, out_dir / f"movie_{safe}.{plan.fmt}", fmt=plan.fmt, fps=plan.fps, tween=plan.tween
        )
        shutil.rmtree(work, ignore_errors=True)

    return main.stat().st_size


async def submit_timelapse(
    req: TimelapseRequest, jobs: JobManager, engine: Engine, settings: Settings
) -> TimelapseCreated:
    """Validate + compile the request, then submit the ``timelapse`` render job.

    Validation order mirrors ``submit_export_geotiff``: catalog resolve
    (404 unknown / 422 builder products), ROI geometry (422), frame windows
    (422 on a bad range / < 2 frames / over budget), then the Phase-10 compile —
    honesty wall (422 post on non-RGB), draft/pacing plan, GIF cap — all
    before any Earth Engine work.
    """
    _, product = resolve_catalog(req.dataset, req.product)  # 404 unknown / 422 builder product
    require_single_window(product)
    roi = req.roi.to_domain()  # 422 on malformed geometry
    bbox = roi if isinstance(roi, BBox) else roi.bounds

    try:
        windows = frame_windows(
            req.dates.start,
            req.dates.end,
            mode=req.step.mode,
            interval_days=req.step.interval_days,
            window_days=req.step.window_days,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if len(windows) < 2:
        raise HTTPException(422, "A timelapse needs at least 2 frames; widen the date range.")

    post = _build_post_options(req, product.is_rgb)  # 422 on the honesty wall
    fallback = "hls" if req.fallback_source else None
    plan = _compile_plan(req, len(windows))
    native_dim = native_max_dim(bbox, req.dataset)

    # The GIF cap is on the *post-smoothing* frame count — tween inserts
    # (n-1)*tween cross-fades that all live in RAM at encode time.
    expanded = len(windows) + (len(windows) - 1) * plan.tween
    if plan.fmt == "gif" and expanded > _MAX_GIF_FRAMES:
        detail = (
            f"GIF is capped at {_MAX_GIF_FRAMES} frames ({expanded} after "
            f"{plan.tween}× smoothing); use mp4/webm, a coarser step, or less smoothing."
            if plan.tween
            else f"GIF is capped at {_MAX_GIF_FRAMES} frames ({expanded} requested); "
            "use mp4/webm or a coarser step."
        )
        raise HTTPException(422, detail)

    render_id = uuid4().hex
    title = req.title or _default_title(req)
    annotations = AnnotationOptions(
        date_label=req.annotations.date_label,
        colorbar=req.annotations.colorbar,
        scale_bar=req.annotations.scale_bar,
        attribution=req.annotations.attribution,
    )
    even_dims = plan.fmt in ("mp4", "webm")
    params_json = json.dumps(req.model_dump(mode="json"))
    roi_json = req.roi.model_dump_json()

    def runner(ctx: JobContext) -> dict[str, Any]:
        out_dir = render_dir(settings, render_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        _insert_running_row(
            engine, render_id, title, req, params_json, roi_json, plan.fps, plan.fmt
        )

        try:
            manifest = render_frames(
                req.dataset,
                req.product,
                roi,
                windows,
                out_dir=out_dir,
                max_dim=plan.max_dim,
                even_dims=even_dims,
                vis_min=req.vis_min,
                vis_max=req.vis_max,
                annotations=annotations,
                composite_mode=req.composite,
                post=post,
                fallback_source=fallback,
                native_max_dim=native_dim,
                on_progress=lambda done, total: ctx.progress(done, total, f"frame {done}/{total}"),
                on_frame=lambda index, status, total: ctx.publish(
                    "frame", {"index": index, "status": status, "total": total}
                ),
                should_cancel=ctx.cancelled.is_set,
            )
            movie_bytes: int | None = None
            if manifest.rendered_count >= (2 if manifest.cancelled else 1):
                movie_bytes = _encode_all(manifest, out_dir, plan, plan.extras)
        except BaseException:
            status = "cancelled" if ctx.cancelled.is_set() else "failed"
            _update_row(engine, render_id, status=status)
            raise

        _update_row(
            engine,
            render_id,
            status="cancelled" if manifest.cancelled else "succeeded",
            frame_count=manifest.rendered_count,
            movie_bytes=movie_bytes,
        )
        return {"render_id": render_id}

    job_id = await jobs.submit("timelapse", json.loads(params_json), runner)
    return TimelapseCreated(job_id=job_id, render_id=render_id)


# ── The render's own row (worker thread) ──


def _insert_running_row(
    engine: Engine,
    render_id: str,
    title: str,
    req: TimelapseRequest,
    params_json: str,
    roi_json: str,
    fps: int,
    fmt: str,
) -> None:
    now = utcnow_iso()
    row = Render(
        id=render_id,
        title=title,
        dataset=req.dataset,
        product=req.product,
        params_json=params_json,
        roi_json=roi_json,
        status="running",
        frame_count=None,
        fps=fps,
        format=fmt,
        movie_bytes=None,
        created_at=now,
        updated_at=now,
    )
    with Session(engine) as session:
        session.add(row)
        session.commit()


def _update_row(engine: Engine, render_id: str, **fields: Any) -> None:
    with Session(engine) as session:
        row = session.get(Render, render_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = utcnow_iso()
        session.add(row)
        session.commit()
