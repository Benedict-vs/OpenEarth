"""Requests that build one composite image: tiles, thumbnail, export, pixel value."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from openearth_api.schemas.common import DateRangeIn, RoiIn, VizOverrides

CompositeMode = Literal["mean", "date_window", "single_scene"]


class TilesRequest(BaseModel):
    """Per-mode requirements (enforced in the service, 422 on violation):
    mean → ``dates``; date_window → ``target_date`` (± ``half_window_days``);
    single_scene → ``timestamp_ms``.
    """

    dataset: str
    product: str
    roi: RoiIn | None = None
    composite: CompositeMode = "mean"
    dates: DateRangeIn | None = None
    target_date: date | None = None
    half_window_days: int = Field(default=3, ge=0, le=30)
    timestamp_ms: int | None = None
    viz_overrides: VizOverrides | None = None
    # Data-adaptive vis range: compute the scale from the composite's own
    # percentiles (``compute_vis_range``) instead of the catalog default. Ignored
    # for RGB products and when an explicit ``viz_overrides`` range is supplied.
    auto_range: bool = False
    # Reference window that unlocks the CH4_ANOMALY quicklook (a builder product
    # that 422s without it): the target is the composite's ``target_date``.
    methane_ref: DateRangeIn | None = None
    # Reference window for two-window compare products (``needs_ref``, e.g. DNBR /
    # FLOOD_VV_CHANGE): pre = ``ref``, post = ``dates``. Kept distinct from
    # ``methane_ref`` (a later cleanup can unify them). 422 when absent.
    ref: DateRangeIn | None = None


class LegendOut(BaseModel):
    min: float
    max: float
    unit: str
    palette: list[str]
    display_scale: float
    is_rgb: bool
    description: str


class TileResponse(BaseModel):
    tile_url: str
    expires_at: datetime
    attribution: str
    legend: LegendOut


class ThumbnailRequest(TilesRequest):
    width: int = Field(default=1024, ge=64, le=2048)


class ScenesRequest(BaseModel):
    dataset: str
    product: str
    roi: RoiIn | None = None
    dates: DateRangeIn


class SceneOut(BaseModel):
    timestamp_ms: int
    datetime_utc: datetime


class ExportGeotiffRequest(BaseModel):
    """A GeoTIFF export of the current composite. Composite fields mirror
    ``TilesRequest`` (minus ``viz_overrides`` — raw values, no colour scaling);
    ``scale_m`` overrides the dataset's native metres-per-pixel. ``roi`` is
    required — a global native-resolution export is unbounded compute.
    """

    dataset: str
    product: str
    roi: RoiIn
    composite: CompositeMode = "mean"
    dates: DateRangeIn | None = None
    target_date: date | None = None
    half_window_days: int = Field(default=3, ge=0, le=30)
    timestamp_ms: int | None = None
    scale_m: int | None = Field(default=None, ge=1)
    # Reference windows, as on ``TilesRequest``: ``ref`` for two-window compare
    # products, ``methane_ref`` for the CH4_ANOMALY quicklook. 422 when missing.
    methane_ref: DateRangeIn | None = None
    ref: DateRangeIn | None = None


class InspectRequest(BaseModel):
    """One point sample of the current composite. The composite fields mirror
    ``TilesRequest`` (minus ``viz_overrides`` — a single pixel value has no
    colour scaling); ``lon``/``lat`` are the sample point in EPSG:4326 degrees.
    The ``roi`` still governs how the composite is built, not where it is read.
    """

    dataset: str
    product: str
    roi: RoiIn | None = None
    composite: CompositeMode = "mean"
    dates: DateRangeIn | None = None
    target_date: date | None = None
    half_window_days: int = Field(default=3, ge=0, le=30)
    timestamp_ms: int | None = None
    # Reference windows, as on ``TilesRequest``: ``ref`` for two-window compare
    # products, ``methane_ref`` for the CH4_ANOMALY quicklook. 422 when missing.
    methane_ref: DateRangeIn | None = None
    ref: DateRangeIn | None = None
    lon: float
    lat: float


class InspectResult(BaseModel):
    """A ``value`` of ``null`` means the pixel is masked (no data at that
    location) — not an error. Multiply by ``display_scale`` for display units."""

    value: float | None
    band: str
    unit: str
    display_scale: float
