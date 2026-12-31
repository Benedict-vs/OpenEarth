"""UNEP's published plumes: known sources and the comparison with a detection."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel


class UnepSourceOut(BaseModel):
    source_id: str
    lat: float
    lon: float
    n_plumes: int
    first: date
    last: date
    last_sentinel2: date | None  # None: only ever seen by Landsat, which the Lab cannot open
    q_median_kg_h: float


class UnepSourcesOut(BaseModel):
    sources: list[UnepSourceOut]
    table_end: date  # last Sentinel-2 image in the table; later images are not in it
    attribution: str


class UnepPlumeOut(BaseModel):
    """A plume UNEP published for the same image. The shares are None without a mask of ours."""

    plume_id: str
    source_id: str
    lat: float
    lon: float
    q_kg_h: float
    q_sigma_kg_h: float
    outline: dict[str, Any]  # GeoJSON MultiPolygon, EPSG:4326
    mask_in_outline: float | None
    outline_covered: float | None


class UnepComparisonOut(BaseModel):
    """An empty list is no evidence of a plume-free image: UNEP lists confirmed plumes only."""

    plumes: list[UnepPlumeOut]
    table_end: date
    attribution: str
