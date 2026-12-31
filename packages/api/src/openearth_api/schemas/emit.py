"""EMIT plumes and their match with a detection."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class EmitPlumeOut(BaseModel):
    """One EMIT methane plume complex. ``provenance`` distinguishes the source."""

    plume_id: str
    outline: dict[str, Any]  # GeoJSON geometry (Polygon/MultiPolygon, EPSG:4326)
    time_utc: str
    provenance: Literal["gee_v001", "lpdaac_v002"]
    max_enh_ppm_m: float | None
    max_enh_lat: float | None
    max_enh_lon: float | None
    q_kg_h: float | None  # emission rate — V002 only; null for the frozen GEE mirror
    q_sigma_kg_h: float | None
    source_scenes: list[str]


class EmitPlumesOut(BaseModel):
    """Plume list plus which source paths were queried (the GEE freeze is honest)."""

    plumes: list[EmitPlumeOut]
    provenance_paths: list[Literal["gee_v001", "lpdaac_v002"]]


class EmitMatchOut(BaseModel):
    plume: EmitPlumeOut
    distance_km: float
    dt_hours: float  # signed: plume time − detection scene time


class EmitMatchResult(BaseModel):
    """Stored on a detection (``emit_json``): the outcome of a cross-match run."""

    checked_at: str
    provenance_paths: list[Literal["gee_v001", "lpdaac_v002"]]
    matches: list[EmitMatchOut]
