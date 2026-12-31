"""Methane Lab: sites, scenes, analysis, detections, screening, ML scan, validation."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from openearth_api.models import DetectionStatus
from openearth_api.schemas.common import BBoxIn
from openearth_api.schemas.emit import EmitMatchResult


def _require_ordered(start: date | None, end: date | None, what: str) -> None:
    """Reject a reversed date pair (either side may be absent)."""
    if start is not None and end is not None and end < start:
        raise ValueError(f"{what}: end ({end}) must not be before start ({start}).")


class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    bbox: BBoxIn
    date_hint_start: date | None = None
    date_hint_end: date | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _ordered_hint(self) -> SiteIn:
        _require_ordered(self.date_hint_start, self.date_hint_end, "date hint")
        return self


class SitePatch(BaseModel):
    """Partial update — only provided fields change (unset fields untouched)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    bbox: BBoxIn | None = None
    date_hint_start: date | None = None
    date_hint_end: date | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _ordered_hint(self) -> SitePatch:
        # Only when both arrive together; a one-sided patch is checked against
        # the stored row in the service.
        _require_ordered(self.date_hint_start, self.date_hint_end, "date hint")
        return self


class SiteOut(BaseModel):
    id: int
    name: str
    bbox: BBoxIn
    date_hint_start: date | None
    date_hint_end: date | None
    notes: str | None
    created_at: str


class SceneInfoOut(BaseModel):
    """One S2 scene's metadata for the scene picker. ``ref_ok`` flags a scene
    clear enough (cloud ≤ 30 %) to serve as an MBMP reference."""

    scene_id: str
    time: datetime
    cloud_pct: float
    relative_orbit: int
    spacecraft: str
    sun_zenith_deg: float
    view_zenith_deg: float
    amf: float
    ref_ok: bool


class AnalyzeRequest(BaseModel):
    """``site_id`` and/or ``roi`` locate the analysis — with both, ``roi`` is
    the analysis bbox and the detection stays linked to the site (site ROIs
    are browse-scale and exceed the 20 m chip limit). ``seed`` makes the
    Monte Carlo reproducible; a re-run with the same seed is bit-for-bit."""

    site_id: int | None = None
    roi: BBoxIn | None = None
    target_scene_id: str = Field(min_length=1)
    reference_scene_id: str | None = None
    # The automatic reference (MBMP only): a median over up to 5 same-orbit scenes, or the
    # best-ranked single scene. A given reference_scene_id is single mode.
    reference_mode: Literal["single", "composite"] = "composite"
    method: Literal["mbmp", "mbsp"] = "mbmp"
    k_sigma: float = Field(default=2.0, ge=0.5, le=5.0)
    min_area_px: int = Field(default=5, ge=1, le=100000)
    source_lonlat: tuple[float, float] | None = None
    # numpy's default_rng rejects negatives — fail at submit, not after the EE work.
    seed: int = Field(default=0, ge=0)

    @field_validator("source_lonlat")
    @classmethod
    def _finite_source(cls, v: tuple[float, float] | None) -> tuple[float, float] | None:
        if v is None:
            return v
        lon, lat = v
        if not (math.isfinite(lon) and math.isfinite(lat)):
            raise ValueError("source_lonlat must be finite.")
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ValueError(f"source_lonlat out of range: lon={lon}, lat={lat}.")
        return v

    @model_validator(mode="after")
    def _reference_is_not_the_target(self) -> AnalyzeRequest:
        # Differencing a scene against itself gives ΔΩ ≡ 0 — a misleading
        # "no plume" that looks like a real result.
        if self.reference_scene_id is not None and self.reference_scene_id == self.target_scene_id:
            raise ValueError("reference_scene_id must differ from target_scene_id.")
        return self

    @model_validator(mode="after")
    def _composite_excludes_explicit_reference(self) -> AnalyzeRequest:
        # An explicit reference scene IS single mode, and MBSP has no reference to combine.
        # A request that leaves the mode out is stored as what runs.
        if "reference_mode" not in self.model_fields_set:
            if self.reference_scene_id is not None or self.method == "mbsp":
                self.reference_mode = "single"
        elif self.reference_mode == "composite" and self.reference_scene_id is not None:
            raise ValueError(
                "reference_mode='composite' cannot be combined with an explicit "
                "reference_scene_id (pick one: a chosen scene is single-reference mode)."
            )
        return self


class DetectionOut(BaseModel):
    """Summary row for the detection feed (headline numbers only)."""

    id: str
    site_id: int | None
    source: str
    status: DetectionStatus
    method: str
    scene_id: str
    scene_time_utc: str
    q_kg_h: float | None
    q_sigma_kg_h: float | None
    xch4_max_ppb: float | None
    u10_ms: float | None
    wind_from_deg: float | None
    score: float | None = None  # ML candidate score (max prob); None for physics rows
    # EMIT plume matches: count when a cross-match has run, None = never checked.
    emit_matches: int | None = None
    # Read-time ML↔physics agreement (fix 8), derived live from physics rows on
    # the same site+scene: agree (physics found a plume) / physics_no_plume
    # (physics ran, empty) / physics_not_run. None for physics rows.
    physics_agreement: Literal["agree", "physics_no_plume", "physics_not_run"] | None = None
    # Empirical noise-floor context (fix 1 + fix 9b), derived at read time from the
    # packaged noise floor. floor_source: "site" (own site) | "global"
    # (unknown/custom) | None (floor not frozen). below_noise_floor: q_kg_h ≤ floor —
    # indistinguishable from this pipeline's retrieval noise. Physics AND ML rows.
    noise_floor_kg_h: float | None = None
    floor_source: Literal["site", "global"] | None = None
    below_noise_floor: bool = False
    flags: list[str]
    created_at: str
    updated_at: str


class DetectionDetailOut(DetectionOut):
    """Full detail: numbers, params, mask + overlay geometry, validation, EMIT."""

    reference_scene_id: str | None
    ime_kg: float | None
    notes: str | None
    result: dict[str, Any]
    params: dict[str, Any]
    mask_geojson: dict[str, Any] | None
    # Map image-source corners, [[w,n],[e,n],[e,s],[w,s]] (EPSG:4326).
    overlay_bounds: list[list[float]] | None
    validation: dict[str, Any] | None
    emit_json: EmitMatchResult | None = None  # EMIT cross-match evidence (migration 5)


class DetectionPatch(BaseModel):
    status: DetectionStatus | None = None
    notes: str | None = None
    # Human verdict: "contradicted" is never assigned automatically (core
    # validation); an explicit null clears it. Re-running /validate keeps it.
    verdict: Literal["contradicted"] | None = None


SCREENING_MAX_DAYS = 731  # two years of weekly reductions


class ScreeningRequest(BaseModel):
    """S5P Tier-1 screening over a bbox. ``top_n`` hotspots fit the job result."""

    roi: BBoxIn
    start: date
    end: date
    background_days: int = Field(default=30, ge=1, le=365)
    cell_deg: float = Field(default=0.05, gt=0.0, le=1.0)
    sigma_thresh: float = Field(default=2.0, ge=0.0)
    top_n: int = Field(default=50, ge=1, le=500)

    @model_validator(mode="after")
    def _bounded_window(self) -> ScreeningRequest:
        if self.end <= self.start:
            raise ValueError(f"end ({self.end}) must be after start ({self.start}).")
        # One EE round-trip per week: a multi-year request is a runaway job.
        if (self.end - self.start).days > SCREENING_MAX_DAYS:
            raise ValueError(f"Screening spans at most {SCREENING_MAX_DAYS} days per request.")
        return self


class MlScanRequest(BaseModel):
    """Scan a site's S2 scenes over a date range with the ONNX U-Net ranker.

    ``roi``, when given, is the analysis bbox (site ROIs are browse-scale and
    exceed the 20 m chip limit); hits stay linked to ``site_id`` either way."""

    site_id: int
    roi: BBoxIn | None = None
    start: date
    end: date
    max_scenes: int | None = Field(default=None, ge=1, le=200)

    @model_validator(mode="after")
    def _ordered_window(self) -> MlScanRequest:
        # A reversed window "succeeded" with zero scenes scanned.
        if self.end <= self.start:
            raise ValueError(f"end ({self.end}) must be after start ({self.start}).")
        return self


class MlStatusOut(BaseModel):
    """ML model availability for the Settings page (never raises when absent)."""

    model_config = ConfigDict(protected_namespaces=())  # allow model_* field names

    model_loaded: bool
    model_version: str | None = None
    latency_ms_p50: float | None = None


class ReferenceEventOut(BaseModel):
    id: int
    source: str
    event_time_utc: str
    lat: float
    lon: float
    q_kg_h: float | None
    q_sigma_kg_h: float | None
    imported_at: str


class NoiseFloorOut(BaseModel):
    """Per-site noise-floor context for the Lab panel (static, before a run)."""

    floor_kg_h: float | None
    floor_source: Literal["site", "global"] | None
    detect_rate: float | None  # share of plume-free pairs that "detected" (site only)
    n_pairs: int | None


class ValidationImportOut(BaseModel):
    imported: int
    skipped: int  # unreadable/unplaceable records (bad coords, non-Point, no date)
    duplicates: int = 0  # already imported (same source, time, position) — not re-added
    # Imported events whose rate was present in the source but not stored: an
    # ambiguous unit (unit-agnostic column under unit="auto") or the >500 t/h
    # sanity guard. The events still import and cross-match (space + time).
    rates_dropped: int = 0


class ValidationOut(BaseModel):
    verdict: Literal["confirmed", "plausible", "unvalidated", "contradicted"]
    matched_event_ids: list[int]
