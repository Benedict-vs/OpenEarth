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

from openearth.timelapse import (
    DEFAULT_DEFLICKER_STRENGTH,
    DRAFT_MAX_DIM,
    MAX_DIM_4K,
    AnnotationOptions,
    PostOptions,
    render_frames,
)
from openearth.timelapse_movie import (
    MAX_DIM_GIF,
    CropRatio,
    MovieFormat,
    compose_extra_frames,
    encode_movie,
    plan_fps,
)
from openearth.timelapse_post import GradeOptions
from openearth_api.models import Render, utcnow_iso
from openearth_api.schemas import ExtrasIn, TimelapseCreated, TimelapseRequest
from openearth_api.services.timelapse_gallery import render_dir
from openearth_api.services.timelapse_preflight import native_limit, resolve_windows

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine

    from openearth.geometry import ROI
    from openearth.settings import Settings
    from openearth.timelapse_windows import FrameWindow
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
    """What a render does, settled at submit (draft, size, pacing, post-processing)."""

    roi: ROI
    windows: list[FrameWindow]
    post: PostOptions
    max_dim: int
    fps: int
    fmt: MovieFormat
    tween: int
    extras: ExtrasIn
    native_max_dim: int


def _compile_plan(req: TimelapseRequest) -> _RenderPlan:
    """Validate the request and settle the render, before any Earth Engine work.

    After the shared checks of ``resolve_windows`` (404/422): at least 2 frames,
    the honesty wall (422 post-processing on non-RGB), and the GIF cap.
    """
    _, product, roi, windows = resolve_windows(req)
    if len(windows) < 2:
        raise HTTPException(422, "A timelapse needs at least 2 frames; widen the date range.")
    post = _build_post_options(req, product.is_rgb)

    draft = req.draft
    fmt = "mp4" if draft else req.format  # draft is always a quick mp4 (decision 10)
    tween = 0 if draft else req.tween
    # Decision 9 REVERSED (2026-07-22 acceptance review): the native clamp is gone —
    # EE's getThumbURL upscales the native data smoothly and the larger frame plus a
    # decent encode simply looks better. Honesty moved to the manifest's
    # native_max_dim ("render 1080 px · native 445 px"), not to a hard cap.
    requested_dim = min(req.max_dim, DRAFT_MAX_DIM) if draft else req.max_dim
    max_dim = min(requested_dim, MAX_DIM_4K)
    if fmt == "gif":
        max_dim = min(max_dim, MAX_DIM_GIF)
        _check_gif_cap(len(windows), tween)
    return _RenderPlan(
        roi=roi,
        windows=windows,
        post=post,
        max_dim=max_dim,
        fps=plan_fps(len(windows), duration_s=req.duration_s, fps=req.fps),
        fmt=fmt,
        tween=tween,
        extras=ExtrasIn() if draft else req.extras,
        native_max_dim=native_limit(roi, req.dataset),
    )


def _check_gif_cap(n_windows: int, tween: int) -> None:
    """422 a GIF over the frame cap.

    The cap is on the *post-smoothing* frame count — tween inserts (n-1)*tween
    cross-fades that all live in RAM at encode time.
    """
    expanded = n_windows + (n_windows - 1) * tween
    if expanded <= _MAX_GIF_FRAMES:
        return
    detail = (
        f"GIF is capped at {_MAX_GIF_FRAMES} frames ({expanded} after "
        f"{tween}× smoothing); use mp4/webm, a coarser step, or less smoothing."
        if tween
        else f"GIF is capped at {_MAX_GIF_FRAMES} frames ({expanded} requested); "
        "use mp4/webm or a coarser step."
    )
    raise HTTPException(422, detail)


def _encode_all(frames: list[Path], out_dir: Path, plan: _RenderPlan) -> int:
    """Encode the hero movie (+ cards/watermark) and any crop variants; return hero bytes."""
    extras = plan.extras

    def encode(paths: list[Path], dest: Path) -> None:
        encode_movie(paths, dest, fmt=plan.fmt, fps=plan.fps, tween=plan.tween)

    def encode_with_extras(dest: Path, work: Path, crop: CropRatio | None = None) -> None:
        try:
            composed = compose_extra_frames(
                frames,
                work,
                crop=crop,
                watermark=extras.watermark,
                title_card=extras.title_card,
                end_card=extras.end_card,
                card_hold=max(1, round(plan.fps * 1.5)),
            )
            encode(composed, dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    main = out_dir / f"movie.{plan.fmt}"
    if extras.title_card or extras.end_card or extras.watermark:
        encode_with_extras(main, out_dir / ".extras_main")
    else:
        encode(frames, main)
    for crop in extras.crops:
        safe = crop.replace(":", "_")
        encode_with_extras(out_dir / f"movie_{safe}.{plan.fmt}", out_dir / f".extras_{safe}", crop)
    return main.stat().st_size


async def submit_timelapse(
    req: TimelapseRequest, jobs: JobManager, engine: Engine, settings: Settings
) -> TimelapseCreated:
    """Validate + compile the request, then submit the ``timelapse`` render job."""
    plan = _compile_plan(req)
    render_id = uuid4().hex

    def runner(ctx: JobContext) -> dict[str, Any]:
        return _run_render(ctx, req, plan, render_id, engine, settings)

    job_id = await jobs.submit("timelapse", req.model_dump(mode="json"), runner)
    return TimelapseCreated(job_id=job_id, render_id=render_id)


def _run_render(
    ctx: JobContext,
    req: TimelapseRequest,
    plan: _RenderPlan,
    render_id: str,
    engine: Engine,
    settings: Settings,
) -> dict[str, Any]:
    """The job (worker thread): row → frames → movies → final row state."""
    out_dir = render_dir(settings, render_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    _insert_running_row(engine, render_id, req, plan)

    try:
        manifest = render_frames(
            req.dataset,
            req.product,
            plan.roi,
            plan.windows,
            out_dir=out_dir,
            max_dim=plan.max_dim,
            even_dims=plan.fmt in ("mp4", "webm"),
            vis_min=req.vis_min,
            vis_max=req.vis_max,
            annotations=AnnotationOptions(
                date_label=req.annotations.date_label,
                colorbar=req.annotations.colorbar,
                scale_bar=req.annotations.scale_bar,
                attribution=req.annotations.attribution,
            ),
            composite_mode=req.composite,
            post=plan.post,
            fallback_source="hls" if req.fallback_source else None,
            native_max_dim=plan.native_max_dim,
            on_progress=lambda done, total: ctx.progress(done, total, f"frame {done}/{total}"),
            on_frame=lambda index, status, total: ctx.publish(
                "frame", {"index": index, "status": status, "total": total}
            ),
            should_cancel=ctx.cancelled.is_set,
        )
        movie_bytes: int | None = None
        if manifest.rendered_count >= (2 if manifest.cancelled else 1):
            movie_bytes = _encode_all(manifest.frame_paths, out_dir, plan)
    except BaseException:
        # A failed render offers no download, so don't keep the movies it did finish.
        for movie in out_dir.glob("movie*"):
            movie.unlink(missing_ok=True)
        _update_row(engine, render_id, status="cancelled" if ctx.cancelled.is_set() else "failed")
        raise

    _update_row(
        engine,
        render_id,
        status="cancelled" if manifest.cancelled else "succeeded",
        frame_count=manifest.rendered_count,
        movie_bytes=movie_bytes,
    )
    return {"render_id": render_id}


# ── The render's own row (worker thread) ──


def _insert_running_row(
    engine: Engine, render_id: str, req: TimelapseRequest, plan: _RenderPlan
) -> None:
    now = utcnow_iso()
    row = Render(
        id=render_id,
        title=req.title or _default_title(req),
        dataset=req.dataset,
        product=req.product,
        params_json=json.dumps(req.model_dump(mode="json")),
        roi_json=req.roi.model_dump_json(),
        status="running",
        frame_count=None,
        fps=plan.fps,
        format=plan.fmt,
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
