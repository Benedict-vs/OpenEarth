"""Timelapse Studio: render request, preflight and gallery."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from openearth_api.models import RenderStatus
from openearth_api.schemas.common import DateRangeIn, RoiIn


class StepIn(BaseModel):
    """How the date range is sliced into frames (mirrors core ``frame_windows``)."""

    mode: Literal["interval", "monthly", "quarterly"] = "interval"
    interval_days: int = Field(default=16, ge=1, le=366)
    window_days: int | None = Field(default=None, ge=1, le=366)


class AnnotationsIn(BaseModel):
    date_label: bool = True
    colorbar: bool = True
    scale_bar: bool = True
    attribution: str | None = None


class GradeIn(BaseModel):
    """A colour grade (decision 5): a declared tone curve + composable sliders."""

    curve: Literal["natural", "vivid", "cinematic"] = "natural"
    brightness: float = Field(default=0.0, ge=-1.0, le=1.0)
    contrast: float = Field(default=0.0, ge=-1.0, le=1.0)
    saturation: float = Field(default=1.0, ge=0.0, le=2.0)


class ExtrasIn(BaseModel):
    """Share extras, re-encoded from the kept frames (never a re-render)."""

    title_card: str | None = Field(default=None, max_length=120)
    end_card: str | None = Field(default=None, max_length=120)
    watermark: str | None = Field(default=None, max_length=60)
    crops: list[Literal["1:1", "9:16"]] = Field(default_factory=list)

    @field_validator("crops")
    @classmethod
    def _dedupe_crops(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))  # keep order, drop duplicates


# "composite" (show the composited/gap-filled pixel), "raw" (leave holes
# transparent), or "tint:#RRGGBB" (Survey — paint remaining holes).
_CLOUD_DISPLAY_RE = re.compile(r"^(composite|raw|tint:#[0-9a-fA-F]{6})$")


class TimelapseRequest(BaseModel):
    """A timelapse render request. ``roi`` is required — no global timelapse.

    Every Phase-10 field defaults to the legacy behaviour (mean composite, no
    post-processing, no fallback, 1080 longest edge), so an old client renders
    byte-equivalent output.
    """

    title: str | None = Field(default=None, max_length=200)
    dataset: str
    product: str
    roi: RoiIn
    dates: DateRangeIn
    step: StepIn = Field(default_factory=StepIn)
    fps: int = Field(default=6, ge=1, le=30)
    # Duration-first authoring (decision 8): when set, the fps is derived from the
    # frame count to hit ~this many seconds. Mutually exclusive with an explicit fps.
    duration_s: float | None = Field(default=None, gt=0.0, le=120.0)
    format: Literal["mp4", "gif", "webm"] = "mp4"
    # Cap raised 1920 → 3840 after the Stage 0 4K spike. Upscaling past the ROI's
    # native GSD is allowed (decision-9 reversal): honesty is the manifest's
    # native_max_dim readout, not a server-side clamp.
    max_dim: int = Field(default=1080, ge=64, le=3840)
    tween: int = Field(default=0, ge=0, le=4)
    annotations: AnnotationsIn = Field(default_factory=AnnotationsIn)
    vis_min: float | None = None
    vis_max: float | None = None
    # ── Phase 10 production knobs ──
    preset: str | None = Field(default=None, max_length=60)
    composite: Literal["mean", "median", "clearest"] = "mean"
    cloud_display: str = "composite"
    gap_fill: bool = False
    deflicker: bool = False
    grade: GradeIn | None = None
    fallback_source: bool = False
    draft: bool = False
    extras: ExtrasIn = Field(default_factory=ExtrasIn)

    @field_validator("cloud_display")
    @classmethod
    def _valid_cloud_display(cls, value: str) -> str:
        if not _CLOUD_DISPLAY_RE.match(value):
            raise ValueError('cloud_display must be "composite", "raw", or "tint:#RRGGBB".')
        return value

    @model_validator(mode="after")
    def _duration_xor_fps(self) -> TimelapseRequest:
        if self.duration_s is not None and "fps" in self.model_fields_set:
            raise ValueError(
                "Set either fps (frame-first) or duration_s (duration-first), not both."
            )
        return self


class PreflightRequest(BaseModel):
    """A cheap availability probe (decision 11) — collection aggregates only."""

    dataset: str
    product: str
    roi: RoiIn
    dates: DateRangeIn
    step: StepIn = Field(default_factory=StepIn)
    composite: Literal["mean", "median", "clearest"] = "mean"
    fallback_source: bool = False


class PreflightWindowOut(BaseModel):
    start: date
    end: date
    label: str
    scene_count: int
    mean_cloud: float | None = None  # scene-level cloud %, where the source reports it
    source: str  # which ladder source supplied the count (primary or fallback)
    # Data-quality warning for the window (currently only Landsat SLC-off wedge
    # gaps: thin post-2003 windows whose only scenes are gap-striped Landsat-7).
    advisory: str | None = None


class PreflightOut(BaseModel):
    """Per-window availability + the native-resolution ceiling for the ROI."""

    windows: list[PreflightWindowOut]
    frame_count: int  # windows with ≥1 scene somewhere on the ladder
    empty_count: int
    native_max_dim: int  # the sensor limit readout — the UI labels upscaled renders with it


class TimelapseCreated(BaseModel):
    job_id: str
    render_id: str


class RenderUpdateIn(BaseModel):
    """Editable render metadata — currently just the gallery title."""

    title: str = Field(min_length=1, max_length=200)


class RenderOut(BaseModel):
    """Gallery row: SQL row + a couple of fields surfaced from ``params_json``."""

    id: str
    title: str
    dataset: str
    product: str
    status: RenderStatus
    frame_count: int | None
    fps: int
    format: Literal["mp4", "gif", "webm"]
    movie_bytes: int | None
    created_at: str
    updated_at: str
    # Phase 10 — read from params_json (no migration): draft chip + preset name +
    # the crop variants that were also encoded (for the gallery download menu).
    draft: bool = False
    preset: str | None = None
    crops: list[str] = Field(default_factory=list)


class RenderDetailOut(RenderOut):
    """A render row plus its parsed ``manifest.json`` (``None`` until finished)."""

    roi: RoiIn
    params: dict[str, Any]
    manifest: dict[str, Any] | None
