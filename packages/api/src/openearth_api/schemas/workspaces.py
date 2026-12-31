"""Saved AOIs and workspaces."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from openearth_api.schemas.common import DateRangeIn, RoiIn, VizOverrides


class AoiIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    roi: RoiIn


class AoiOut(BaseModel):
    id: int
    name: str
    roi: RoiIn
    created_at: str


class WorkspaceLayer(BaseModel):
    """One layer's persisted shape — data identity plus display state, but no
    mint (tile URLs expire; they are re-minted on load, not restored)."""

    dataset: str
    product: str
    label: str
    opacity: float
    visible: bool
    viz_overrides: VizOverrides | None = None
    auto_range: bool = False
    # Reference window of a two-window compare product. Without it the restored
    # layer cannot be minted. Absent in snapshots saved before it was recorded.
    ref: DateRangeIn | None = None


class WorkspaceDate(BaseModel):
    """The Explore view's time state. Phase 8 (``v: 2``) is the window/period
    model: a **window** (``center`` ± ``half_window_days``) and a **period**
    (``period_start``/``period_end``). The v1 fields (``mode``/``start``/``end``/
    ``target_date``) are kept optional so old snapshots still validate and the
    client migrates them on load. The server validates shape, never semantics."""

    # v2 — window + period
    center: date | None = None
    period_start: date | None = None
    period_end: date | None = None
    # ``half_window_days`` spans both versions (v1 date-window half-width, v2
    # window half-width). Widened to the window custom bound (0–183 d).
    half_window_days: int = Field(ge=0, le=183)
    # v1 — kept optional for migration
    mode: Literal["range", "single"] | None = None
    start: date | None = None
    end: date | None = None
    target_date: date | None = None


class WorkspaceState(BaseModel):
    """A restorable snapshot of the Explore view. ``v`` is a schema version so
    the shape can migrate explicitly instead of being guessed at load time; an
    unknown version fails validation rather than being silently misread. v1
    snapshots still load (the client migrates them to the window/period model)."""

    v: Literal[1, 2]
    layers: list[WorkspaceLayer]
    roi: RoiIn | None = None
    date: WorkspaceDate
    wind: bool


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    state: WorkspaceState


class WorkspaceOut(BaseModel):
    id: int
    name: str
    state: WorkspaceState
    created_at: str
    updated_at: str
