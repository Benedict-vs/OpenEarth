"""Datasets, products and ROI presets."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

from openearth_api.schemas.common import BBoxIn, PolygonIn


class ProductOut(BaseModel):
    key: str
    name: str
    display_unit: str
    vis_min: float
    vis_max: float
    valid_min: float
    valid_max: float
    display_scale: float
    palette: list[str]
    description: str
    is_rgb: bool
    methane_only: bool
    requires_builder: bool
    needs_ref: bool = False  # two-window compare product (pre + post) → show a ref picker
    # Effective inclusive coverage (product override, else dataset); None = unbounded.
    available_from: date | None = None
    available_to: date | None = None


class DatasetOut(BaseModel):
    id: str
    title: str
    collection_id: str
    attribution: str
    default_scale_m: int
    is_custom: bool
    available_from: date | None = None
    available_to: date | None = None
    products: list[ProductOut]


class CustomDatasetIn(BaseModel):
    toml: str


class RoiPresetOut(BaseModel):
    name: str
    category: Literal["continent", "country", "city", "methane_site"]
    # Always the bounds; ``polygon`` (when set) is the actual ROI to apply.
    bbox: BBoxIn
    polygon: PolygonIn | None = None
    date_hint: tuple[date, date] | None = None
