"""Timelapse render: one Earth Engine frame per date window, with burned-in annotations.

:func:`render_frames` is the only part of the timelapse that contacts Earth Engine.
The pure steps around it have their own modules: ``timelapse_windows`` (dates),
``timelapse_annotate`` (burn-ins), ``timelapse_post`` (display post-processing) and
``timelapse_movie`` (encoding).
"""

from __future__ import annotations

import io
import json
import math
import os
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from PIL import Image

from openearth.catalog import get_dataset
from openearth.composites import CompositeMode, build_composite
from openearth.ee.render import compute_vis_range, geo_dimensions, rgb_range_stats, thumb_url
from openearth.errors import EmptyCollectionError, JobError, classify_ee_error
from openearth.geometry import M_PER_DEG, BBox
from openearth.timelapse_annotate import annotate_frame, render_colorbar, scale_bar_spec
from openearth.timelapse_post import (
    FILL_CAP_WINDOWS,
    VIS_SAMPLE_WINDOWS,
    ForwardFiller,
    GradeOptions,
    NonDisplayFrameError,
    apply_gain,
    apply_lut,
    blend_fill_seams,
    deflicker_gains,
    frame_luminance,
    grade,
    highlight_shoulder_lut,
    resolve_sequence_exposure,
    shoulder_knee_out,
    tint_holes,
    valid_fraction,
)

if TYPE_CHECKING:
    from openearth.catalog.models import ProductSpec
    from openearth.geometry import ROI
    from openearth.timelapse_windows import FrameWindow

FRAME_FETCH_WORKERS = 4  # ThreadPoolExecutor width (EE semaphore still gates round-trips)
# Dead-pipeline breaker: if the first this-many *completed* windows yield no
# rendered frame yet at least one failed, Earth Engine is failing consistently —
# abort instead of burning the remaining mints (empty windows alone never trip
# it; a run of winter gaps is legitimate).
EARLY_ABORT_PROBE = 8

# The 4K cap adopted after the Stage 0 spike proved getThumbURL serves 3840×2160.
MAX_DIM_4K = 3840
# Draft mode (decision 10): a fast, small preview at this longest edge.
DRAFT_MAX_DIM = 480
# The strength used when deflicker is toggled on as a boolean (API surfaces a
# switch, core takes a 0–1 strength).
DEFAULT_DEFLICKER_STRENGTH = 0.6

# Native ground sample distance per source (m) — the resolution lock (decision 9):
# a frame is never up-sampled past its sensor's native GSD.
NATIVE_GSD_M: dict[str, float] = {
    "s2": 10.0,
    "hls": 30.0,
    "landsat": 30.0,
    "s1": 10.0,
    "s5p": 1113.0,
    "emit": 60.0,
}
DEFAULT_GSD_M = 30.0

# Frames are fetched with urllib (export.py precedent — core keeps no HTTP
# client dependency); the fetch is injectable so offline tests supply bytes.
FetchFn = Callable[[str], bytes]

FrameStatus = Literal["rendered", "empty", "failed"]

# A stalled connection must fail its one frame, not hang the whole render.
_FETCH_TIMEOUT_S = 120

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class AnnotationOptions:
    """Which burn-ins to composite onto each frame.

    ``attribution`` overrides the dataset's own attribution string when set.
    """

    date_label: bool = True
    colorbar: bool = True
    scale_bar: bool = True
    attribution: str | None = None


@dataclass(frozen=True)
class PostOptions:
    """Display-frame post-processing knobs (Phase 10 — all default to off/legacy).

    ``gap_fill`` forward-fills holes ≤ :data:`FILL_CAP_WINDOWS` old; ``deflicker_strength``
    ∈ [0, 1] (0 = off) matches per-frame luminance to a rolling anchor; ``grade`` is a
    colour grade; ``tint_hole_color`` paints any remaining holes for Survey honesty.
    Every one touches RGB *display* frames only — the honesty wall (hard rule 1).
    """

    gap_fill: bool = False
    deflicker_strength: float = 0.0
    grade: GradeOptions | None = None
    tint_hole_color: tuple[int, int, int] | None = None

    def modifies_pixels(self) -> bool:
        """True when any knob would alter or annotate pixels before the burn-in."""
        return (
            self.gap_fill
            or self.deflicker_strength > 0.0
            or (self.grade is not None and not self.grade.is_identity())
            or self.tint_hole_color is not None
        )

    def to_manifest(self) -> dict[str, Any]:
        grade = self.grade
        return {
            "gap_fill": self.gap_fill,
            "gap_fill_cap_windows": FILL_CAP_WINDOWS if self.gap_fill else None,
            # Fix D rides with gap-fill: borrowed regions are exposure-matched and
            # feathered (in-mask only — provenance untouched).
            "seam_blend": self.gap_fill,
            "deflicker_strength": self.deflicker_strength,
            "grade": None
            if grade is None
            else {
                "curve": grade.curve,
                "brightness": grade.brightness,
                "contrast": grade.contrast,
                "saturation": grade.saturation,
            },
            "tint_hole_color": None
            if self.tint_hole_color is None
            else "#{:02x}{:02x}{:02x}".format(*self.tint_hole_color),
        }


@dataclass(frozen=True)
class FrameResult:
    """The outcome for one window: a rendered PNG on disk, empty, or failed.

    ``source`` is the dataset the frame actually came from (the primary, or a
    fallback when the source ladder stepped down); ``valid_fraction`` /
    ``filled_fraction`` are the per-frame honesty surfaces (hard rule 3).
    """

    window: FrameWindow
    status: FrameStatus
    path: Path | None
    source: str | None = None
    valid_fraction: float | None = None
    filled_fraction: float | None = None


@dataclass(frozen=True)
class FrameManifest:
    """Everything a movie encoder and the gallery need about a render."""

    dataset: str
    product: str
    width: int
    height: int
    vis: tuple[float, float]
    results: list[FrameResult] = field(default_factory=list)
    # True when the render was stopped mid-way but had ≥1 rendered frame to keep
    # (a "partial" render); False for a normal complete render.
    cancelled: bool = False
    # Phase 10 manifest v2 (additive — v1 readers ignore these): the compositing
    # reducer and the post-processing settings that produced this render.
    composite: CompositeMode = "mean"
    post: dict[str, Any] = field(default_factory=dict)
    # The region's native sensor limit (longest edge, px) at render time. Renders
    # may exceed it since the decision-9 reversal (upscaling allowed); recording
    # it here keeps the "render 1080 px · native 445 px" honesty readout possible.
    native_max_dim: int | None = None
    # The fixed highlight-shoulder tone curve applied to every frame of an HDR
    # RGB sequence (fix C), e.g. {"knee_in": 0.34, "knee_out": 0.85}; None when
    # the render is plain linear. Display-only; ``vis`` is the true minted range.
    tone: dict[str, Any] | None = None

    @property
    def frame_paths(self) -> list[Path]:
        """Dense, in-order paths of the rendered frames (no holes)."""
        return [r.path for r in self.results if r.status == "rendered" and r.path is not None]

    @property
    def rendered_count(self) -> int:
        return sum(1 for r in self.results if r.status == "rendered")

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable manifest: movie (dense) index → date window.

        Rendered frames carry their dense movie index (aligned with the
        ``frame_XXXX.png`` filenames); skipped windows record ``index=null``
        with their empty/failed status so the gallery is honest.
        """
        frames: list[dict[str, Any]] = []
        dense = 0
        for r in self.results:
            index: int | None = None
            if r.status == "rendered":
                index = dense
                dense += 1
            frames.append(
                {
                    "index": index,
                    "start": r.window.start.isoformat(),
                    "end": r.window.end.isoformat(),
                    "label": r.window.label,
                    "status": r.status,
                    # Honesty surfaces (hard rule 3) — present for every frame.
                    "source": r.source,
                    "valid_fraction": r.valid_fraction,
                    "filled_fraction": r.filled_fraction,
                }
            )
        return {
            "dataset": self.dataset,
            "product": self.product,
            "width": self.width,
            "height": self.height,
            "vis": [self.vis[0], self.vis[1]],
            "cancelled": self.cancelled,
            "composite": self.composite,
            "post": self.post,
            "native_max_dim": self.native_max_dim,
            "tone": self.tone,
            "frames": frames,
        }


def _fetch_bytes(url: str) -> bytes:
    """Default frame fetcher: GET an Earth-Engine-minted thumb URL.

    No retry (the URL mint already retried through ``ee_call``); a non-200
    raises ``urllib.error.HTTPError``, which the caller records as ``failed``.
    """
    with urllib.request.urlopen(url, timeout=_FETCH_TIMEOUT_S) as response:  # EE-minted URL
        data: bytes = response.read()
    return data


def _is_empty_error(exc: BaseException) -> bool:
    """True when *exc* means the composite had no imagery (skip, don't fail)."""
    if isinstance(exc, EmptyCollectionError):
        return True
    return classify_ee_error(exc)[0] == "empty"


def _frame_dimensions(bbox: BBox, max_dim: int, even_dims: bool) -> tuple[int, int]:
    """Aspect-correct (W, H) for every frame; rounded down to even for video.

    yuv420p/libx264 reject odd dimensions and every frame must match the movie
    exactly, so the rounding happens once, up front, before any frame renders.
    """
    dims = geo_dimensions(bbox, max_dim)
    if "x" in dims:
        w_str, h_str = dims.split("x")
        w, h = int(w_str), int(h_str)
    else:  # geo_dimensions falls back to a bare longest-edge for degenerate aspect
        w = h = int(dims)
    if even_dims:
        w -= w % 2
        h -= h % 2
    return (max(2, w), max(2, h))


def _sample_rgb_exposure(
    dataset: str,
    product: str,
    spec: ProductSpec,
    roi: ROI,
    windows: list[FrameWindow],
    composite_mode: CompositeMode,
) -> tuple[float, float, float | None] | None:
    """Sample RGB percentiles on evenly spaced windows → one sequence exposure.

    Up to :data:`VIS_SAMPLE_WINDOWS` windows (first/last always included) each
    contribute robust ``(p1, p99)`` stats; a window that is empty or errors just
    contributes nothing (resilience — a broken probe must not kill the render).
    ``None`` when no window had stats.
    """
    n = len(windows)
    k = min(VIS_SAMPLE_WINDOWS, n)
    indices = sorted({round(i * (n - 1) / (k - 1)) for i in range(k)}) if k > 1 else [0]
    ranges: list[tuple[float, float] | None] = []
    for idx in indices:
        window = windows[idx]
        try:
            image = build_composite(
                product,
                roi,
                window.start,
                window.end_exclusive,
                source=dataset,
                mode=composite_mode,
            )
            ranges.append(rgb_range_stats(image, spec, roi))
        except Exception:  # a failed probe window is "no stats", never fatal
            ranges.append(None)
    return resolve_sequence_exposure(ranges, valid_min=spec.valid_min, valid_max=spec.valid_max)


def _resolve_vis_range(
    dataset: str,
    product: str,
    spec: ProductSpec,
    roi: ROI,
    windows: list[FrameWindow],
    vis_min: float | None,
    vis_max: float | None,
    composite_mode: CompositeMode,
) -> tuple[float, float, float | None]:
    """One vis range for the whole render (no per-frame auto-scale flicker).

    Returns ``(lo, hi, knee_in)``. Request overrides win verbatim. Fully-auto
    RGB gets the sampled sequence exposure (fix C): an envelope range over
    sampled windows, plus a highlight-shoulder knee when the sequence is HDR
    (snow scenes) — ``knee_in`` is ``None`` for a plain linear range. Non-RGB
    keeps the ``compute_vis_range`` middle-window path. Computed once and
    reused for every frame and the colorbar.
    """
    if vis_min is not None and vis_max is not None:
        return (vis_min, vis_max, None)

    if spec.is_rgb:
        if vis_min is None and vis_max is None:
            sampled = _sample_rgb_exposure(dataset, product, spec, roi, windows, composite_mode)
            if sampled is not None:
                return sampled
        # Partial override / no stats: catalog defaults fill the missing side.
        lo = vis_min if vis_min is not None else spec.vis_min
        hi = vis_max if vis_max is not None else spec.vis_max
        return (lo, hi, None)

    mid = windows[len(windows) // 2]
    mid_image = build_composite(
        product, roi, mid.start, mid.end_exclusive, source=dataset, mode=composite_mode
    )
    try:
        computed = compute_vis_range(mid_image, spec, roi)
    except Exception as exc:  # empty mid window falls back to catalog defaults
        if _is_empty_error(exc):
            computed = (spec.vis_min, spec.vis_max)
        else:
            raise
    lo = vis_min if vis_min is not None else computed[0]
    hi = vis_max if vis_max is not None else computed[1]
    return (lo, hi, None)


def native_pixels(bbox: BBox, gsd_m: float) -> int:
    """Longest-edge native pixel count for *bbox* at *gsd_m* (cosine-corrected width)."""
    center_lat, _ = bbox.center
    width_m = abs(bbox.width_deg) * M_PER_DEG * math.cos(math.radians(center_lat))
    height_m = abs(bbox.height_deg) * M_PER_DEG
    return max(2, int(max(width_m, height_m) / max(gsd_m, 1e-6)))


def native_max_dim(bbox: BBox, dataset: str) -> int:
    """The resolution lock: the largest honest longest-edge for *dataset* over *bbox*."""
    return native_pixels(bbox, NATIVE_GSD_M.get(dataset, DEFAULT_GSD_M))


def _cleanup_staging(out_dir: Path) -> None:
    for pattern in (".staging_*.png", ".filled_*.png"):
        for staging in out_dir.glob(pattern):
            staging.unlink(missing_ok=True)


@dataclass(frozen=True)
class _WorkOut:
    """The concurrent fetch stage's result for one window (pre-finalisation)."""

    window: FrameWindow
    status: FrameStatus
    staging: Path | None  # annotated frame (legacy) or raw RGBA (post-processing path)
    source: str | None
    valid_fraction: float | None


def _load_rgba(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.array(im.convert("RGBA"))


def _save_rgba(arr: np.ndarray, path: Path) -> None:
    Image.fromarray(arr).save(path, format="PNG")  # (H, W, 4) uint8 → RGBA


def _resolve_ladder(
    dataset: str, product: str, spec: ProductSpec, fallback_source: str | None
) -> list[tuple[str, ProductSpec]]:
    """Primary source, then the fallback dataset when it carries the same product."""
    ladder: list[tuple[str, ProductSpec]] = [(dataset, spec)]
    if fallback_source is not None and fallback_source != dataset:
        try:
            fb_spec = get_dataset(fallback_source).get(product)
        except KeyError:
            return ladder  # fallback source lacks this product → no step-down
        if fb_spec.is_rgb == spec.is_rgb:
            ladder.append((fallback_source, fb_spec))
    return ladder


@dataclass(frozen=True)
class _FrameMaker:
    """The settings every frame of one render shares, and the steps one frame goes through."""

    product: str
    roi: ROI
    ladder: list[tuple[str, ProductSpec]]
    size: tuple[int, int]
    vis: tuple[float, float]
    tone_lut: np.ndarray | None
    composite_mode: CompositeMode
    post: PostOptions
    product_is_rgb: bool
    date_label: bool
    attribution: str
    colorbar: Image.Image | None
    scale_bar: tuple[float, int] | None
    out_dir: Path
    fetch: FetchFn

    @property
    def deferred(self) -> bool:
        """Frames are staged raw and annotated only after the post-processing."""
        return self.post.modifies_pixels() or self.tone_lut is not None

    def make(self, window: FrameWindow) -> _WorkOut:
        """Fetch one window and stage its frame (runs concurrently)."""
        staging = self.out_dir / f".staging_{window.index:04d}.png"
        try:
            base, source = self._fetch_display(window)
        except Exception as exc:  # empty → skip; anything else → failed (not raised)
            status: FrameStatus = "empty" if _is_empty_error(exc) else "failed"
            return _WorkOut(window, status, None, None, None)
        if self.tone_lut is not None:
            base = Image.fromarray(
                apply_lut(np.asarray(base), self.tone_lut, product_is_rgb=self.product_is_rgb)
            )
        vf = valid_fraction(np.asarray(base))
        if self.deferred:
            base.save(staging, format="PNG")  # raw RGBA — annotate after post-processing
        else:
            self._annotate(base, window).convert("RGB").save(staging, format="PNG")
        return _WorkOut(window, "rendered", staging, source, vf)

    def finalize(self, arr: np.ndarray, window: FrameWindow, dest: Path) -> None:
        """grade → tint holes → annotate → save the final RGB frame."""
        post = self.post
        if post.grade is not None and not post.grade.is_identity():
            arr = grade(arr, post.grade, product_is_rgb=self.product_is_rgb)
        if post.tint_hole_color is not None:
            arr = tint_holes(arr, post.tint_hole_color, product_is_rgb=self.product_is_rgb)
        annotated = self._annotate(Image.fromarray(arr), window)  # (H, W, 4) uint8 → RGBA
        annotated.convert("RGB").save(dest, format="PNG")

    def _annotate(self, img: Image.Image, window: FrameWindow) -> Image.Image:
        return annotate_frame(
            img,
            label=window.label if self.date_label else "",
            attribution=self.attribution,
            colorbar=self.colorbar,
            scale_bar=self.scale_bar,
        )

    def _fetch_display(self, window: FrameWindow) -> tuple[Image.Image, str]:
        """Fetch the raw display frame over the source ladder; raise on empty/fail."""
        width, height = self.size
        vmin, vmax = self.vis
        for src, src_spec in self.ladder:
            try:
                image = build_composite(
                    self.product,
                    self.roi,
                    window.start,
                    window.end_exclusive,
                    source=src,
                    mode=self.composite_mode,
                )
                url = thumb_url(
                    image,
                    src_spec,
                    self.roi,
                    vis_min=vmin,
                    vis_max=vmax,
                    dimensions=f"{width}x{height}",
                )
            except Exception as exc:
                if _is_empty_error(exc):
                    continue  # step down the ladder; empty-everywhere raises below
                raise
            data = self.fetch(url)
            if not data.startswith(_PNG_MAGIC):
                raise ValueError("EE returned a non-PNG payload")
            with Image.open(io.BytesIO(data)) as opened:
                base = opened.convert("RGBA")
            if base.size != self.size:
                base = base.resize(self.size)
            return base, src
        raise EmptyCollectionError("no imagery for this window across the source ladder")


@dataclass(frozen=True)
class _PendingFrame:
    """A gap-filled frame that waits for the deflicker gains of the whole sequence."""

    staging: Path
    window: FrameWindow
    index: int
    luminance: float | None


class _Sequence:
    """The frames in window order: dense numbering, gap filling, deflicker."""

    def __init__(self, maker: _FrameMaker) -> None:
        self._maker = maker
        self._filler = (
            ForwardFiller(product_is_rgb=maker.product_is_rgb) if maker.post.gap_fill else None
        )
        self._pending: list[_PendingFrame] = []
        self.results: list[FrameResult] = []
        self.rendered = 0
        self.failed = 0

    def add(self, out: _WorkOut) -> int | None:
        """Record one window; returns its movie index, None when it has no frame."""
        if out.status != "rendered" or out.staging is None:
            if self._filler is not None:
                self._filler.skip()  # a window without a frame still ages the donor pixels
            if out.status == "failed":
                self.failed += 1
            filled = 0.0 if out.status == "empty" else None
            self.results.append(
                FrameResult(out.window, out.status, None, out.source, out.valid_fraction, filled)
            )
            return None

        index = self.rendered
        final = self._frame_path(index)
        filled_fraction = 0.0
        if self._maker.deferred:
            filled_fraction = self._post_process(out.staging, out.window, index)
        else:
            os.replace(out.staging, final)  # already annotated
        self.results.append(
            FrameResult(
                out.window, "rendered", final, out.source, out.valid_fraction, filled_fraction
            )
        )
        self.rendered += 1
        return index

    def _frame_path(self, index: int) -> Path:
        return self._maker.out_dir / f"frame_{index:04d}.png"

    def _post_process(self, staging: Path, window: FrameWindow, index: int) -> float:
        """Fill the gaps, then finish the frame or hold it for deflicker; the filled share."""
        arr = _load_rgba(staging)
        staging.unlink(missing_ok=True)
        filled_fraction = 0.0
        if self._filler is not None:
            arr, fill = self._filler.push(arr)  # forward-fill in window order
            filled_fraction = fill.filled_fraction
            if fill.mask is not None:  # fix D: dissolve the paste seam
                arr = blend_fill_seams(arr, fill.mask, product_is_rgb=self._maker.product_is_rgb)
        if self._maker.post.deflicker_strength > 0.0:  # needs the whole sequence
            held = self._maker.out_dir / f".filled_{index:04d}.png"
            _save_rgba(arr, held)
            self._pending.append(_PendingFrame(held, window, index, frame_luminance(arr)))
        else:
            self._maker.finalize(arr, window, self._frame_path(index))
        return filled_fraction

    def finish(self) -> None:
        """Deflicker the held frames against the rolling luminance anchor and burn them in.

        Runs over the salvaged frames too when the render was cancelled.
        """
        if not self._pending:
            return
        gains = deflicker_gains(
            [p.luminance for p in self._pending], strength=self._maker.post.deflicker_strength
        )
        for pending, gain in zip(self._pending, gains, strict=True):
            arr = apply_gain(
                _load_rgba(pending.staging), gain, product_is_rgb=self._maker.product_is_rgb
            )
            self._maker.finalize(arr, pending.window, self._frame_path(pending.index))
            pending.staging.unlink(missing_ok=True)


def render_frames(
    dataset: str,
    product: str,
    roi: ROI,
    windows: list[FrameWindow],
    *,
    out_dir: Path,
    max_dim: int,
    even_dims: bool,
    vis_min: float | None,
    vis_max: float | None,
    annotations: AnnotationOptions,
    composite_mode: CompositeMode = "mean",
    post: PostOptions | None = None,
    fallback_source: str | None = None,
    native_max_dim: int | None = None,
    fetch: FetchFn = _fetch_bytes,
    on_progress: Callable[[int, int], None] | None = None,
    on_frame: Callable[[int | None, FrameStatus, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> FrameManifest:
    """Render one PNG per *window* into *out_dir* and write ``manifest.json``.

    All frames share one geometry (even dimensions for video) and one vis range.
    Fully-auto RGB renders resolve that range by sampling a few windows (fix C);
    an HDR sequence (e.g. seasonal snow) additionally mints with the extended
    range and passes every frame through one fixed highlight-shoulder LUT
    (recorded as manifest ``tone``) so highlights keep texture without pumping.
    Per window: build the ``composite_mode`` composite (mean/median/clearest) over
    the per-window source ladder (primary → *fallback_source* on empty), mint the
    thumb through ``ee_call``, fetch the PNG, apply the requested *post*-processing
    (gap-fill → deflicker → grade → hole tint — all display-only, RGB frames only),
    then burn in the annotations. Empty composites are recorded ``empty`` and
    skipped; a non-PNG/failed fetch is recorded ``failed``. Rendered frames are
    re-indexed densely (``frame_0000.png`` = first rendered).

    ``on_progress(done, total)`` fires per completed window; ``on_frame(dense_index
    _or_None, status, total)`` fires per completed window with its movie index
    (``None`` when skipped) for live previews. The manifest records per-frame
    ``source``/``valid_fraction``/``filled_fraction`` and the ``composite``/``post``
    settings (hard rule 3) whatever mode runs; *native_max_dim* (the region's
    sensor limit, computed by the caller) is stored for the upscale readout.

    Back-compat (hard rule 2): with the defaults (mean, no post, no fallback) the
    frame builder annotates in the concurrent stage and the consumer ``os.replace``s
    each frame exactly as before — byte-identical output. Post-processing only
    engages the deferred-annotation path when a knob is actually set.

    Resilience: a window whose mint/fetch fails is recorded ``failed`` (not raised);
    the dead-pipeline breaker aborts only when EE is failing *consistently* (see
    :data:`EARLY_ABORT_PROBE`). On cancel, frames rendered so far are kept
    (``cancelled=True``); deflicker's finalisation pass still runs over them. Raises
    :class:`JobError` only when *nothing* rendered.
    """
    if not windows:
        raise JobError("Timelapse render needs at least one window.")

    post = post or PostOptions()
    out_dir.mkdir(parents=True, exist_ok=True)
    dataset_spec = get_dataset(dataset)
    spec = dataset_spec.get(product)

    # Honesty wall (hard rule 1): the artifact killers touch display frames only.
    if post.modifies_pixels() and not spec.is_rgb:
        raise NonDisplayFrameError(
            f"Post-processing was requested on non-RGB product {dataset}/{product}; "
            "gap-fill / deflicker / grade / tint are display-only."
        )

    bbox = roi if isinstance(roi, BBox) else roi.bounds
    width, height = _frame_dimensions(bbox, max_dim, even_dims)
    vmin, vmax, knee_in = _resolve_vis_range(
        dataset, product, spec, roi, windows, vis_min, vis_max, composite_mode
    )

    colorbar: Image.Image | None = None
    if annotations.colorbar and not spec.is_rgb:
        cb_w = max(120, min(width // 4, 320))
        cb_h = max(18, round(height * 0.028))
        colorbar = render_colorbar(spec.palette, vmin, vmax, width=cb_w, height=cb_h)

    maker = _FrameMaker(
        product=product,
        roi=roi,
        ladder=_resolve_ladder(dataset, product, spec, fallback_source),
        size=(width, height),
        vis=(vmin, vmax),
        # Fix C: an HDR RGB sequence mints with the extended range and every frame
        # passes through the same fixed shoulder LUT — no per-frame adaptation.
        tone_lut=highlight_shoulder_lut(knee_in) if knee_in is not None else None,
        composite_mode=composite_mode,
        post=post,
        product_is_rgb=spec.is_rgb,
        date_label=annotations.date_label,
        attribution=annotations.attribution or dataset_spec.attribution,
        colorbar=colorbar,
        scale_bar=scale_bar_spec(bbox, width) if annotations.scale_bar else None,
        out_dir=out_dir,
        fetch=fetch,
    )
    sequence = _Sequence(maker)
    total = len(windows)
    cancelled = False
    try:
        with ThreadPoolExecutor(max_workers=FRAME_FETCH_WORKERS) as pool:
            futures = [pool.submit(maker.make, w) for w in windows]
            for i, fut in enumerate(futures):
                if should_cancel is not None and should_cancel():
                    for pending in futures[i:]:
                        pending.cancel()
                    cancelled = True
                    break  # salvage what rendered so far (after the pool drains)
                out = fut.result()
                index = sequence.add(out)
                if on_frame is not None:
                    on_frame(index, out.status, total)
                if on_progress is not None:
                    on_progress(i + 1, total)
                if i + 1 == EARLY_ABORT_PROBE and sequence.rendered == 0 and sequence.failed >= 1:
                    for pending in futures[i + 1 :]:
                        pending.cancel()
                    raise JobError(
                        f"Earth Engine failing consistently — aborted after {EARLY_ABORT_PROBE} "
                        "windows with no usable frame."
                    )
        sequence.finish()
    finally:  # after the pool has drained: a frame in flight still writes its file
        _cleanup_staging(out_dir)

    if sequence.rendered == 0:
        raise JobError(
            "cancelled"
            if cancelled
            else "Timelapse produced no usable frames (all windows empty or failed)."
        )

    manifest = FrameManifest(
        dataset,
        product,
        width,
        height,
        (vmin, vmax),
        sequence.results,
        cancelled=cancelled,
        composite=composite_mode,
        post={**post.to_manifest(), "fallback_source": fallback_source},
        native_max_dim=native_max_dim,
        tone=None
        if knee_in is None
        else {"knee_in": round(knee_in, 4), "knee_out": round(shoulder_knee_out(knee_in), 4)},
    )
    _write_manifest(out_dir / "manifest.json", manifest)
    return manifest


def _write_manifest(dest: Path, manifest: FrameManifest) -> None:
    """Write the manifest atomically (temp + os.replace)."""
    tmp = dest.parent / (dest.name + ".tmp")
    tmp.write_text(json.dumps(manifest.to_dict(), indent=2))
    os.replace(tmp, dest)
