"""Methane detection orchestrator: scenes → chips → wind → retrieval →
inversion → masking → quantification, in 7 labeled, cancellable steps.

Everything science-critical is delegated to the tested modules; this file wires
them and manages progress/cancellation. Offline tests fake ``list_scenes``,
``fetch_chip`` and ``sample_wind_at`` in this namespace.
"""

from __future__ import annotations

import math
import threading
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cache, partial
from typing import TYPE_CHECKING, Literal

import numpy as np
from numpy.typing import NDArray

from openearth.errors import JobError, RetrievalError
from openearth.methane.constants import SIGMA_U10_FLOOR_MS
from openearth.methane.conversion import (
    CH4Lut,
    delta_omega_to_xch4_ppb,
    edge_fractions,
    invert_fractional_signal,
    load_lut,
    load_mask_lut,
)
from openearth.methane.evidence import (
    BLIND_FRACTION_MAX,
    SURFACE_CHANGE_CUT,
    SURFACE_CORRELATION_CUT,
    ReferenceQuality,
    blind_fraction,
    blind_pixels,
    chip_flags,
    reference_quality,
    surface_change,
    surface_correlation,
)
from openearth.methane.flare import nhi_hot_mask
from openearth.methane.ime import EmissionEstimate, McParams, quantify
from openearth.methane.plume import PlumeMask, detect_plume, distance_to_mask_m
from openearth.methane.rate_range import RateRange, source_rate_range
from openearth.methane.retrieval import RetrievalChip, fetch_chip, mbsp
from openearth.methane.scenes import (
    S2Scene,
    list_scenes,
    pick_reference_set,
    rank_references,
    require_supported,
)
from openearth.methane.shape import ShapeEvidence, shape_evidence
from openearth.methane.source_plume import (
    SourcePlume,
    clean_signal,
    find_source_plume,
    outline_source_plume,
)
from openearth.methane.wind import (
    GLOBAL_ERA5_HOURLY_ID,
    WindSample,
    sample_wind_at,
)
from openearth.settings import get_settings

if TYPE_CHECKING:
    from openearth.ee.pixels import GridSpec
    from openearth.geometry import BBox

ProgressCallback = Callable[[int, int, str], None]

_TOTAL_STEPS = 7
# Days on each side of the target to gather MBMP reference candidates.
_REFERENCE_WINDOW_DAYS = 130
# Tile cloud above which a scene is not even considered as an automatic reference (%).
_REFERENCE_POOL_MAX_CLOUD = 90.0

# How many ranked candidates an automatic run may fetch in search of a usable reference.
# Each costs one chip download; past the nearest few, the season has moved on anyway.
REFERENCE_ATTEMPTS = 5

# ── Composite reference (the automatic choice, methods §8.7) ────────
# k same-orbit, same-spacecraft reference chips whose per-pixel median replaces
# the single reference (a 50 % breakdown point against an intermittent plume
# contaminating the background). A day that a single reference would be passed over for is
# left out (methods §8.9). Fewer than COMPOSITE_MIN days left → fall back to single (the
# run proceeds; the Lab says why).
COMPOSITE_SIZE = 5
COMPOSITE_MIN = 3
# The reporting LUT interpolates the forward curve on a 0.25-wide AMF grid
# (conversion.forward_signal). A composite's members span a ±120 d window, over
# which the solar zenith drifts; when their AMF max−min exceeds one grid step the
# median-AMF approximation smears across more than one interpolation interval, so
# we flag it (the run still proceeds).
AMF_SPREAD_MAX = 0.25

_DEFAULT_MC = McParams()

# Flag when >5% of masked pixels hit the reporting-LUT high edge (fix 3): on UNEP's images
# a signal that strong is mostly ground, not a strong plume (methods §8.8).
_LUT_HI_CLIP_FLAG_FRACTION = 0.05


@dataclass(frozen=True)
class ReferenceMember:
    """One member of a composite reference (for the Lab's reference block)."""

    scene_id: str
    days_from_target: float
    amf: float


@dataclass(frozen=True)
class SkippedReference:
    """A reference the automatic choice looked at and rejected, and why."""

    scene_id: str
    coverage: float
    changed_fraction: float


@dataclass(frozen=True)
class DetectionResult:
    """The complete result of one methane analysis (all arrays share ``grid``)."""

    target: S2Scene
    reference: S2Scene | None
    method: str
    grid: GridSpec
    delta_r: NDArray[np.float64]  # MBSP or MBMP fractional signal
    delta_omega: NDArray[np.float64]  # mol/m²
    xch4_ppb: NDArray[np.float64]
    rgb: NDArray[np.float32]  # (H,W,3) B4/B3/B2 TOA reflectance — UI context
    plume: PlumeMask
    emission: EmissionEstimate
    wind: WindSample
    calibration: dict[str, float]  # c_target, c_ref, n_excluded_*
    flags: list[str]
    # Per-pass in-mask fractions on the reporting-LUT grid ends (fix 3):
    # target_lo/target_hi/ref_lo/ref_hi. Replaces the whole-chip clip flag.
    clip_fractions: dict[str, float]
    # Composite-reference provenance (Phase 8; "single" or "composite"). For a
    # composite: the members that were medianed, and their AMF max−min spread.
    reference_mode: str = "single"
    reference_members: list[ReferenceMember] = field(default_factory=list)
    composite_amf_spread: float = 0.0
    # NHI flare-hot pixel counts (Phase 9; post-floor, pre-dilation). Ride result_json
    # (no migration).
    n_hot_target: int = 0
    n_hot_reference: int = 0
    # Ground distance (m) from a given source to the nearest flare pixel of either day; None
    # without a source or a flare. A fact, not a flag: it did not tell where plumes are missed.
    flare_distance_m: float | None = None
    # Ground distance (m) from a given source to the nearest masked pixel; None when
    # no source was given or no plume was found. The flag says *whether* the mask
    # touches the source; this says how far off it is.
    source_distance_m: float | None = None
    # |Δ ln reflectance| of the methane-blind bands under the mask, reference → target
    # (evidence.surface_change). None without a reference pass or without a plume.
    surface_change: float | None = None
    # Pixel check of the reference used (evidence.reference_quality); None without one.
    reference_quality: ReferenceQuality | None = None
    # References an automatic run looked at and rejected on their pixels.
    skipped_references: list[SkippedReference] = field(default_factory=list)
    # Plume-shaped test at the given source and the rate it could have seen there (never a
    # mask, a rate or a flag, methods §8.5). None without a source, without a reference
    # pass, or where the field cannot be judged.
    shape: ShapeEvidence | None = None
    # Score of the source test that decides whether there is a plume at the given source
    # (source_plume, methods §8.12). None where it cannot be asked: no source, no reference
    # pass, or too little data around the source.
    source_score: float | None = None
    # Where UNEP's rate for the plume is expected, given ours (rate_range, methods §8.13). Only
    # for a plume the source test outlined: the range was measured on those.
    rate_range: RateRange | None = None


# Below this share of pixels that every composite member has, a level taken over them is
# noise, and each member is scaled by its own pixels instead (declared).
_MIN_SHARED = 0.01


def _median_composite_chip(chips: list[RetrievalChip]) -> RetrievalChip:
    """Per-pixel median across same-orbit reference chips.

    B12 is rebuilt from the median B12/B11 *ratio*. The retrieval works on that ratio, and
    separate medians can take B11 from one day and B12 from another: that made the background
    noisier than a single reference (methods §7.1). Each member's ratio is first divided by
    its own level, so a day that is offset as a whole does not stand out. The level is taken
    over the pixels every member has: over its own ones, a day that covers half the chip would
    be scaled by the ground of that half, and the composite would get a step at its edge.

    A pixel without data in some members (NaN when masked, 0 outside the swath) medians over
    the rest; without data in all of them it is NaN. The nearest member (``chips[0]``) is the
    display anchor — its scene + grid are carried on the composite.
    """
    anchor = chips[0]
    b11 = np.stack([c.bands["B11"] for c in chips]).astype(np.float64)
    b12 = np.stack([c.bands["B12"] for c in chips]).astype(np.float64)
    has_data = (b11 > 0) & (b12 > 0)  # False for NaN as well
    ratio = np.divide(b12, b11, out=np.full(b11.shape, np.nan), where=has_data)
    shared = has_data.all(axis=0)
    bands: dict[str, NDArray[np.float32]] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN slice → NaN, expected
        for name in anchor.bands:
            stack = np.where(has_data, np.stack([c.bands[name] for c in chips]), np.nan)
            bands[name] = np.nanmedian(stack, axis=0).astype(np.float32)
        level = np.nanmedian(
            np.where(shared, ratio, np.nan) if shared.mean() >= _MIN_SHARED else ratio,
            axis=(1, 2),
            keepdims=True,
        )
        median_ratio = np.nanmedian(ratio / level, axis=0) * np.nanmedian(level)
    bands["B12"] = (median_ratio * bands["B11"]).astype(np.float32)
    return RetrievalChip(scene=anchor.scene, grid=anchor.grid, bands=bands)


def _scene_date(scene_id: str) -> datetime:
    """Parse the sensing date from an S2 system:index (``YYYYMMDDT…``)."""
    return datetime.strptime(scene_id[:8], "%Y%m%d")


def choose_reference(
    target: RetrievalChip,
    ranked: list[S2Scene],
    fetch: Callable[[S2Scene], RetrievalChip],
    source_rc: tuple[int, int] | None = None,
    check_cancel: Callable[[], None] = lambda: None,
) -> tuple[RetrievalChip, ReferenceQuality, list[SkippedReference]]:
    """Fetch *ranked* (non-empty) references in order until one passes the pixel check.

    When none of the first ``REFERENCE_ATTEMPTS`` does (a cloudy target fails them all),
    the least bad one is used and the caller flags it: the one that matches the largest
    share of the target's pixels, whether the rest is missing or looks different.
    """
    tried: list[tuple[RetrievalChip, ReferenceQuality]] = []
    for scene in ranked[:REFERENCE_ATTEMPTS]:
        check_cancel()
        chip = fetch(scene)
        quality = reference_quality(target.bands, chip.bands, source_rc)
        tried.append((chip, quality))
        if quality.usable:
            break
    # On a tie the better-ranked scene wins (max keeps the first).
    chosen = max(tried, key=lambda t: (t[1].usable, t[1].matching_share))
    return chosen[0], chosen[1], [_skipped(*t) for t in tried if t is not chosen]


def _skipped(chip: RetrievalChip, quality: ReferenceQuality) -> SkippedReference:
    return SkippedReference(chip.scene.scene_id, quality.coverage, quality.changed_fraction)


def _resolve_source_rc(
    source_lonlat: tuple[float, float] | None, grid: GridSpec
) -> tuple[int, int] | None:
    """Map a (lon, lat) source hint to the grid (row, col) holding it, or None if outside.

    ``x0``/``y0`` are the outer corner of pixel (0, 0), so the containing pixel is the
    floor; rounding shifted half of all sources one pixel down/right.
    """
    if source_lonlat is None:
        return None
    lon, lat = source_lonlat
    col = math.floor((lon - grid.x0) / grid.xscale)
    row = math.floor((grid.y0 - lat) / grid.yscale)
    if 0 <= row < grid.height and 0 <= col < grid.width:
        return (row, col)
    return None


def _overpass_wind(bbox: BBox, when: datetime) -> tuple[WindSample, float, bool]:
    """Central 10 m wind at *when* plus a σ_u10 from the t±1 h spread.

    Returns ``(central_sample, sigma_u10, fallback_used)``. σ_u10 combines the
    three-sample temporal spread with the reanalysis error floor in quadrature.
    """
    samples = [
        sample_wind_at(
            bbox, when + timedelta(hours=dt), fallback_collection_id=GLOBAL_ERA5_HOURLY_ID
        )
        for dt in (0, -1, 1)
    ]
    central = samples[0]
    speeds = np.array([s.speed_ms for s in samples])
    sigma_u10 = float(np.sqrt(np.std(speeds) ** 2 + SIGMA_U10_FLOOR_MS**2))
    fallback_used = central.collection_id == GLOBAL_ERA5_HOURLY_ID
    return central, sigma_u10, fallback_used


class _Steps:
    """Progress and cancellation of one run: a cancelled run stops at its next step."""

    def __init__(self, on_progress: ProgressCallback | None, cancel: threading.Event | None):
        self._on_progress = on_progress
        self._cancel = cancel

    def check_cancel(self) -> None:
        if self._cancel is not None and self._cancel.is_set():
            raise JobError("cancelled")

    def start(self, step: int, label: str) -> None:
        self.check_cancel()
        if self._on_progress is not None:
            self._on_progress(step, _TOTAL_STEPS, label)


# ── Steps 1 + 3: the target and its reference ──


def _find_scenes(bbox: BBox, target_scene_id: str) -> tuple[S2Scene, dict[str, S2Scene]]:
    """The target, and all scenes around it by id: itself, and cloudy ones too.

    The automatic reference choice narrows them down; a given reference may be cloudy."""
    target_day = _scene_date(target_scene_id)
    start = (target_day - timedelta(days=_REFERENCE_WINDOW_DAYS)).date().isoformat()
    end = (target_day + timedelta(days=_REFERENCE_WINDOW_DAYS)).date().isoformat()
    # No cloud limit: the figure is for the whole tile, and a target the user picked can be
    # clear here under 95 %. The automatic reference choice keeps its own limits.
    by_id = {s.scene_id: s for s in list_scenes(bbox, start, end, max_cloud=100.0)}
    target = by_id.get(target_scene_id)
    if target is None:
        raise RetrievalError(
            f"Target scene {target_scene_id!r} not found over this ROI, "
            "or its metadata is incomplete."
        )
    require_supported(target)
    return target, by_id


@dataclass(frozen=True)
class _Reference:
    """The reference pass of an MBMP run."""

    scene: S2Scene  # a composite's nearest member
    chip: RetrievalChip
    # The member median for a composite (declared approximation — solar zenith drifts
    # over the member span), else the scene's own AMF.
    amf: float
    quality: ReferenceQuality
    # The day itself, or a composite's days one by one: the source test uses each.
    days: list[RetrievalChip]
    skipped: list[SkippedReference] = field(default_factory=list)
    # Empty ⇒ a single reference.
    members: list[ReferenceMember] = field(default_factory=list)
    amf_spread: float = 0.0


def _require_curve(scene: S2Scene, lut: CH4Lut) -> None:
    """Refuse a satellite that the table in use has no curve for, before anything is fetched."""
    if scene.spacecraft not in lut.m:
        raise RetrievalError(
            f"The methane table in use (version {lut.version}) has no curve for "
            f"{scene.spacecraft}. Unset OPENEARTH_LUT_PATH to use the packaged table."
        )


def _given_reference(
    target: RetrievalChip,
    scene: S2Scene | None,
    scene_id: str,
    bbox: BBox,
    source_rc: tuple[int, int] | None,
    lut: CH4Lut,
) -> _Reference:
    """The scene the caller asked for: used whatever its pixels look like."""
    if scene is None:
        raise RetrievalError(
            f"Reference scene {scene_id!r} not found, or its metadata is incomplete."
        )
    require_supported(scene)
    _require_curve(scene, lut)
    chip = fetch_chip(scene, bbox)
    quality = reference_quality(target.bands, chip.bands, source_rc)
    return _Reference(scene, chip, scene.amf, quality, [chip])


def _check_days(
    target: RetrievalChip,
    days: list[S2Scene],
    fetch: Callable[[S2Scene], RetrievalChip],
    source_rc: tuple[int, int] | None,
    steps: _Steps,
) -> tuple[list[RetrievalChip], list[SkippedReference]]:
    """The chips of those *days* that pass the pixel check, and the days that fail it.

    A day that cannot be downloaded fails the run: a median over whichever days happened
    to arrive would give the same request different results."""
    # Serial fetches — each rides the shared ee_call semaphore; never a new
    # parallel EE path (k = COMPOSITE_SIZE round-trips per analyze).
    usable: list[RetrievalChip] = []
    left_out: list[SkippedReference] = []
    for i, day in enumerate(days, 1):
        steps.start(3, f"Fetching reference {i} of {len(days)}")
        chip = fetch(day)
        quality = reference_quality(target.bands, chip.bands, source_rc)
        if quality.usable:
            usable.append(chip)
        else:
            left_out.append(_skipped(chip, quality))
    return usable, left_out


def _composite_reference(
    target: RetrievalChip,
    chips: list[RetrievalChip],
    left_out: list[SkippedReference],
    source_rc: tuple[int, int] | None,
) -> _Reference:
    """The per-pixel median over *chips* (nearest first)."""
    used = [chip.scene for chip in chips]
    median = _median_composite_chip(chips)
    amfs = [m.amf for m in used]
    return _Reference(
        scene=used[0],  # nearest member = the display anchor
        chip=median,
        amf=float(np.median(amfs)),
        quality=reference_quality(target.bands, median.bands, source_rc),
        days=chips,
        skipped=left_out,
        members=[
            ReferenceMember(
                scene_id=m.scene_id,
                days_from_target=(m.time - target.scene.time).total_seconds() / 86400.0,
                amf=m.amf,
            )
            for m in used
        ],
        amf_spread=float(max(amfs) - min(amfs)),
    )


def _automatic_reference(
    target: RetrievalChip,
    pool: list[S2Scene],
    bbox: BBox,
    source_rc: tuple[int, int] | None,
    *,
    composite: bool,
    steps: _Steps,
) -> tuple[_Reference | None, list[str]]:
    """Choose the reference from *pool*, with the flags of the choice. None: nothing qualifies."""
    flags: list[str] = []
    usable: list[RetrievalChip] = []
    left_out: list[SkippedReference] = []

    # The days a composite had to leave out come up again in the search for a single one.
    @cache
    def fetch(scene: S2Scene) -> RetrievalChip:
        return fetch_chip(scene, bbox)

    if composite:
        members = pick_reference_set(target.scene, pool, COMPOSITE_SIZE)
        if len(members) >= COMPOSITE_MIN:
            usable, left_out = _check_days(target, members, fetch, source_rc, steps)
        # A median over two days outvotes nothing.
        if len(usable) >= COMPOSITE_MIN:
            reference = _composite_reference(target, usable, left_out, source_rc)
            if reference.amf_spread > AMF_SPREAD_MAX:
                flags.append("composite_amf_spread")
            return reference, flags
        flags.append("composite_reference_unavailable")  # graceful single fallback

    steps.start(3, "Choosing a reference")
    ranked = rank_references(target.scene, pool)
    if not ranked:
        return None, flags
    chip, quality, rejected = choose_reference(target, ranked, fetch, source_rc, steps.check_cancel)
    skipped = {s.scene_id: s for s in [*left_out, *rejected] if s.scene_id != chip.scene.scene_id}
    return (
        _Reference(chip.scene, chip, chip.scene.amf, quality, [chip], list(skipped.values())),
        flags,
    )


def _reference_flags(reference: _Reference) -> list[str]:
    """What makes the reference unusable: missing data, or cloud and snow on either day."""
    flags: list[str] = []
    if not reference.quality.complete:
        flags.append("incomplete_reference")
    if not reference.quality.matches:
        flags.append("reference_mismatch")
    return flags


# ── Step 5: retrieval ──


@dataclass(frozen=True)
class _Pass:
    """One overpass retrieved on its own (MBSP) and inverted with both LUTs."""

    c: float
    n_excluded: int
    hot: NDArray[np.bool_]  # lit-flare pixels, not dilated
    delta_r: NDArray[np.float64]
    d_omega: NDArray[np.float64]  # reporting LUT
    mask_d_omega: NDArray[np.float64]  # frozen mask LUT


def _retrieve_pass(chip: RetrievalChip, amf: float, lut: CH4Lut, mask_lut: CH4Lut) -> _Pass:
    """MBSP on one chip, then ΔR → ΔΩ.

    NHI flare-hot exclusion (Phase 9): a lit gas flare's SWIR thermal signal
    corrupts the B11/B12 retrieval, and a lit→unlit transition between target and
    reference can mimic a plume at the stack. Drop the hot pixels (dilated) from
    the calibration (exclude + robust_cut) and NaN them in ΔR before inversion, so
    a hotspot neither biases c nor invents a plume. The post-floor pixels are kept in
    ``hot``, for their number and their distance to the source.
    """
    spacecraft = chip.scene.spacecraft
    hot = nhi_hot_mask(chip.bands, spacecraft)
    result = mbsp(
        chip.bands["B11"].astype(np.float64),
        chip.bands["B12"].astype(np.float64),
        robust_cut=True,
        exclude=hot,
    )
    delta_r = result.delta_r.copy()
    delta_r[hot] = np.nan
    return _Pass(
        c=result.c,
        n_excluded=result.n_excluded,
        hot=nhi_hot_mask(chip.bands, spacecraft, dilate=False),
        delta_r=delta_r,
        d_omega=invert_fractional_signal(delta_r, lut, spacecraft, amf),
        mask_d_omega=invert_fractional_signal(delta_r, mask_lut, spacecraft, amf),
    )


# ── Step 6: is there a plume at the given source? ──


@dataclass(frozen=True)
class _SourceView:
    """The signal around a given source, and what the source test says about it."""

    delta_r: NDArray[np.float64]
    d_omega: NDArray[np.float64]
    test: SourcePlume


def _look_at_source(
    target: RetrievalChip,
    days: list[RetrievalChip],
    source_rc: tuple[int, int],
    wind: WindSample,
    lut: CH4Lut,
) -> _SourceView | None:
    """Clean the target's signal with the reference *days* and test it at the source.

    The signal is B12 against its prediction on one day, so a single inversion at the target's
    AMF turns it into ΔΩ. None: too little data around the source to judge."""
    signal = clean_signal(target, days, source_rc)
    test = find_source_plume(signal, source_rc, wind.u_ms, wind.v_ms)
    if test is None:
        return None
    delta_r = np.expm1(-signal)
    d_omega = invert_fractional_signal(delta_r, lut, target.scene.spacecraft, target.scene.amf)
    return _SourceView(delta_r, d_omega, test)


# ── After quantification: what speaks for and against the result ──


def _flare_distance_m(
    passes: Sequence[_Pass], grid: GridSpec, source_lonlat: tuple[float, float]
) -> float | None:
    """How far the nearest lit flare of either day is from the source; None without a flare."""
    distances = [distance_to_mask_m(p.hot, grid, *source_lonlat) for p in passes]
    return min((d for d in distances if d is not None), default=None)


def _reference_contaminated(
    reference: _Pass,
    mask_delta_omega: NDArray[np.float64],
    plume: PlumeMask,
    grid: GridSpec,
    k_sigma: float,
    min_area_px: int,
) -> bool:
    """Whether the reference's own signal marks the plume too, for a run without a source point.

    Run the same detector on the reference's OWN mask-LUT ΔΩ. If it marks the reported plume's
    peak too, both days show something there. On UNEP's images that is a sign of ground, not of
    a second plume (methods §8.8), and at a given source it says nothing, so it is not asked
    there. Blobs elsewhere do not count: nearly every real chip has one. So without a plume
    there is no spot to ask about. Zero extra EE round-trips.
    """
    if plume.n_pixels == 0:
        return False
    in_plume = np.where(plume.mask & np.isfinite(mask_delta_omega), mask_delta_omega, -np.inf)
    row, col = np.unravel_index(int(np.argmax(in_plume)), in_plume.shape)
    ref_self = detect_plume(
        reference.mask_d_omega,
        grid,
        k_sigma=k_sigma,
        min_area_px=min_area_px,
        source_rc=(int(row), int(col)),
    )
    # Direct hits only: the firing rates documented for this flag were measured without links.
    return ref_self.n_pixels > 0 and ref_self.source_hit is not False and not ref_self.source_linked


def _shape_at_source(
    target: _Pass,
    reference: _Pass,
    mask_delta_omega: NDArray[np.float64],
    mask_lut: CH4Lut,
    source_rc: tuple[int, int] | None,
    wind: WindSample,
) -> tuple[ShapeEvidence | None, bool]:
    """The plume-shape test at a given source, and whether the ground there is blind.

    Without a source there is no shape test, and the whole area is judged for blindness."""
    mask_ends = (float(mask_lut.delta_omega[0]), float(mask_lut.delta_omega[-1]))
    passes = (target.mask_d_omega, reference.mask_d_omega)
    blind = blind_fraction(*passes, mask_ends, source_rc) > BLIND_FRACTION_MAX
    if source_rc is None:
        return None, blind
    # Blind ground is exactly 0. Left in, it would pass for very quiet scene: noise
    # next to it would look like a plume, and the visible rate would be too low.
    judged = np.where(blind_pixels(*passes, mask_ends), np.nan, mask_delta_omega)
    shape = shape_evidence(judged, source_rc, wind.u_ms, wind.v_ms)
    if shape is not None and blind:
        # A plume at the source is partly hidden, so no rate can be promised.
        shape = replace(shape, q50_t_h=None, q90_t_h=None)
    return shape, blind


def _plume_flags(plume: PlumeMask, target: RetrievalChip, ground_change: float | None) -> list[str]:
    """What makes a mask that is not empty doubtful (flag-only): where it sits, and
    whether it follows the ground (visible bands, changed ground)."""
    flags: list[str] = []
    if plume.source_hit is False:
        flags.append("source_not_in_mask")
    # S2 methane plumes are RGB-invisible; a mask correlated with B4/B3/B2 is
    # tracking a visible surface feature, not gas.
    methane_blind = {b: target.bands[b] for b in ("B4", "B3", "B2")}
    if surface_correlation(plume.mask, methane_blind) > SURFACE_CORRELATION_CUT:
        flags.append("surface_correlated")
    if ground_change is not None and ground_change > SURFACE_CHANGE_CUT:
        flags.append("surface_change")
    return flags


def _clip_fractions(
    plume: PlumeMask, target: _Pass, reference: _Pass | None, lut: CH4Lut
) -> dict[str, float]:
    """Share of masked pixels on each reporting-LUT grid end, per pass (fix 3)."""
    lo, hi = float(lut.delta_omega[0]), float(lut.delta_omega[-1])
    t_lo, t_hi = edge_fractions(target.d_omega, plume.mask, lo, hi)
    r_lo, r_hi = (
        edge_fractions(reference.d_omega, plume.mask, lo, hi)
        if reference is not None
        else (0.0, 0.0)
    )
    return {"target_lo": t_lo, "target_hi": t_hi, "ref_lo": r_lo, "ref_hi": r_hi}


# ── The run ──


def analyze(
    bbox: BBox,
    target_scene_id: str,
    *,
    reference_scene_id: str | None = None,
    reference_mode: Literal["single", "composite"] = "composite",
    method: str = "mbmp",
    k_sigma: float = 2.0,
    min_area_px: int = 5,
    source_lonlat: tuple[float, float] | None = None,
    mc: McParams = _DEFAULT_MC,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> DetectionResult:
    """Run one methane detection over *bbox* for *target_scene_id*.

    ``method='mbmp'`` (default) differences a reference scene (auto-selected
    unless *reference_scene_id* is given); ``'mbsp'`` skips the reference pass.
    A given reference scene is used as it is, but flagged when it does not match the
    target. A target or given reference from an unsupported spacecraft is refused.
    ``reference_mode='composite'`` (default; MBMP only, ignored when an explicit
    *reference_scene_id* is given) takes the per-pixel median over up to
    ``COMPOSITE_SIZE`` same-orbit/same-spacecraft scenes as the reference: it finds more
    known plumes than one scene does (docs/methane_methods.md §8.7). Those that fail the
    pixel check against the target (cloudy or changed here, or not covering the chip) are
    left out (§8.9). Fewer than ``COMPOSITE_MIN`` left falls back to ``'single'`` (``flags``
    gains ``'composite_reference_unavailable'``): the best-ranked scene that passes the
    same check, or the least bad of the first ``REFERENCE_ATTEMPTS``, flagged, when none does.
    With *source_lonlat* and a reference, the source test (``source_plume``, §8.12) decides
    whether there is a plume at the source, and draws and measures it on its own signal. A mark
    of the mask rule at the source that the test does not take for a plume is dropped (``flags``
    gains ``'source_mark_rejected'``). A plume it finds but cannot outline gets no rate
    (``'source_plume_not_outlined'``). With too little data around the source to ask it, the mask
    rule stands alone (``'source_test_unavailable'``).
    No plume above threshold is a valid result (``flags`` gains ``'no_plume'``),
    not an exception.
    """
    if method not in ("mbmp", "mbsp"):
        raise ValueError(f"Unknown method {method!r}; expected 'mbmp' or 'mbsp'.")

    steps = _Steps(on_progress, cancel)
    flags: list[str] = []
    lut = load_lut(get_settings().lut_path)
    # Frozen inversion for masking only — keeps the footprint invariant to reporting-LUT
    # recalibrations (Stage 2); the reported columns/IME use `lut`.
    mask_lut = load_mask_lut()

    steps.start(1, "Listing scenes")
    target, by_id = _find_scenes(bbox, target_scene_id)
    _require_curve(target, lut)

    steps.start(2, "Fetching target chip")
    target_chip = fetch_chip(target, bbox)
    grid = target_chip.grid
    source_rc = _resolve_source_rc(source_lonlat, grid)
    # Chip-validity diagnostics (Phase 9; flag-only, nothing is gated on them).
    flags.extend(chip_flags(target_chip.bands))

    reference: _Reference | None = None
    if method == "mbsp":
        steps.start(3, "skipped")
    elif reference_scene_id is not None:
        # An explicit scene is single mode by construction (composite ignored).
        steps.start(3, "Fetching reference chip")
        reference = _given_reference(
            target_chip, by_id.get(reference_scene_id), reference_scene_id, bbox, source_rc, lut
        )
    else:
        reference, choice_flags = _automatic_reference(
            target_chip,
            [s for s in by_id.values() if s.cloud_pct <= _REFERENCE_POOL_MAX_CLOUD],
            bbox,
            source_rc,
            composite=reference_mode == "composite",
            steps=steps,
        )
        flags.extend(choice_flags)
        if reference is None:
            # Nothing qualified (every candidate > 30 % cloud, or none within
            # 1–120 d): the retrieval below is target-only ΔΩ — numerically MBSP.
            # Record the method that actually ran, not the one requested, so the
            # row never claims a reference-differenced result it does not have.
            flags.append("no_reference_mbsp_fallback")
            method = "mbsp"
    if reference is not None:
        flags.extend(_reference_flags(reference))

    steps.start(4, "Sampling wind")
    wind, sigma_u10, fallback_used = _overpass_wind(bbox, target.time)
    if fallback_used:
        flags.append("wind_fallback_used")

    steps.start(5, "Retrieving + inverting")
    t_pass = _retrieve_pass(target_chip, target.amf, lut, mask_lut)
    r_pass: _Pass | None = None
    delta_r, delta_omega, mask_delta_omega = t_pass.delta_r, t_pass.d_omega, t_pass.mask_d_omega
    if reference is not None:
        # Composite members are same-spacecraft (hard constraint), so the anchor's
        # spacecraft is the whole set's; the AMF is the member median.
        r_pass = _retrieve_pass(reference.chip, reference.amf, lut, mask_lut)
        delta_r = delta_r - r_pass.delta_r
        delta_omega = delta_omega - r_pass.d_omega
        mask_delta_omega = mask_delta_omega - r_pass.mask_d_omega

    steps.start(6, "Detecting plume")
    steps.start(7, "Quantifying (Monte Carlo)")
    # Threshold the plume footprint on the ΔΩ field from the FROZEN mask LUT, so the mask is
    # invariant to reporting-LUT recalibrations while still using the per-pass inversion that
    # actually localises the plume (raw −ΔR masking displaces the mask off-source for MBMP —
    # see docs/methane_methods.md §3/§8). Mass (IME) and the noise bootstrap use the reporting ΔΩ.
    measure = partial(
        quantify,
        grid=grid,
        wind=wind,
        sigma_u10=sigma_u10,
        k_sigma=k_sigma,
        min_area_px=min_area_px,
        source_rc=source_rc,
        mc=mc,
    )
    # At a given source the source test decides, and a plume it finds has its own outline and
    # its own signal. Anything else is left to the mask rule, which may mark a spot elsewhere.
    view: _SourceView | None = None
    if reference is not None and source_rc is not None:
        view = _look_at_source(target_chip, reference.days, source_rc, wind, lut)
    rule = partial(
        detect_plume, grid=grid, k_sigma=k_sigma, min_area_px=min_area_px, source_rc=source_rc
    )
    at_source: tuple[EmissionEstimate, PlumeMask] | None = None
    rate_range: RateRange | None = None
    if view is not None and view.test.found(marked=rule(mask_delta_omega).source_hit is True):
        draw = partial(outline_source_plume, view.test, grid, min_area_px=min_area_px)
        at_source = measure(view.d_omega, outline=lambda k: draw(k_sigma=k))
    if view is not None and at_source is not None and at_source[1].n_pixels > 0:
        emission, plume = at_source
        delta_r, delta_omega = view.delta_r, view.d_omega
        measured = replace(t_pass, d_omega=view.d_omega)
        rate_range = source_rate_range(emission)
    else:
        emission, plume = measure(delta_omega, mask_field=mask_delta_omega)
        measured = t_pass
        if at_source is not None:
            flags.append("source_plume_not_outlined")
        elif view is not None and plume.source_hit:
            flags.append("source_mark_rejected")
        elif view is None and reference is not None and source_rc is not None:
            flags.append("source_test_unavailable")
        if view is not None and plume.source_hit:
            # Something stands out at the source, but the source test does not take it for a
            # plume, or cannot outline one. Measured all the same, changed ground under the
            # source read more than 100 t/h on 6 of 999 days without a plume (§8.12).
            nothing = PlumeMask(np.zeros_like(plume.mask), plume.sigma, k_sigma, 0, 0.0)
            emission, plume = measure(delta_omega, outline=lambda _k: nothing)

    # A given source location must never be silently dropped: outside the chip it
    # was ignored, and with nothing at the source the mask fell back to the chip's
    # peak blob — e.g. a surface residual 1.4 km away reported as "the" plume.
    if source_lonlat is not None and source_rc is None:
        flags.append("source_outside_chip")
    shape: ShapeEvidence | None = None
    ground_change: float | None = None
    if reference is not None and r_pass is not None:
        if source_rc is None and _reference_contaminated(
            r_pass, mask_delta_omega, plume, grid, k_sigma, min_area_px
        ):
            flags.append("possible_reference_contamination")
        shape, blind = _shape_at_source(t_pass, r_pass, mask_delta_omega, mask_lut, source_rc, wind)
        if blind:
            flags.append("blind_ground")
        if plume.n_pixels > 0:
            # Changed ground (soot, burn scar) under the mask: MBMP assumes the reference
            # shows the same surface, and reads the difference as methane.
            ground_change = surface_change(plume.mask, target_chip.bands, reference.chip.bands)
    if plume.n_pixels == 0:
        flags.append("no_plume")
    else:
        flags.extend(_plume_flags(plume, target_chip, ground_change))
    # The source test inverts one signal, not two passes.
    clip_fractions = _clip_fractions(plume, measured, r_pass if measured is t_pass else None, lut)
    # The conversion ends there. On real scenes this is mostly ground, not gas (methods §8.8).
    if clip_fractions["target_hi"] > _LUT_HI_CLIP_FLAG_FRACTION:
        flags.append("lut_hi_clipped_mask")
    flare_distance_m: float | None = None
    if source_lonlat is not None and source_rc is not None:
        passes = [t_pass] if r_pass is None else [t_pass, r_pass]
        flare_distance_m = _flare_distance_m(passes, grid, source_lonlat)

    return DetectionResult(
        target=target,
        reference=reference.scene if reference is not None else None,
        method=method,
        grid=grid,
        delta_r=np.asarray(delta_r, dtype=np.float64),
        delta_omega=np.asarray(delta_omega, dtype=np.float64),
        xch4_ppb=np.asarray(delta_omega_to_xch4_ppb(delta_omega), dtype=np.float64),
        rgb=np.stack([target_chip.bands[b] for b in ("B4", "B3", "B2")], axis=-1).astype(
            np.float32
        ),
        plume=plume,
        emission=emission,
        wind=wind,
        calibration={
            "c_target": t_pass.c,
            "c_ref": r_pass.c if r_pass is not None else float("nan"),
            "n_excluded_target": float(t_pass.n_excluded),
            "n_excluded_ref": float(r_pass.n_excluded) if r_pass is not None else 0.0,
        },
        flags=flags,
        clip_fractions=clip_fractions,
        reference_mode="composite" if reference is not None and reference.members else "single",
        reference_members=reference.members if reference is not None else [],
        composite_amf_spread=reference.amf_spread if reference is not None else 0.0,
        n_hot_target=int(t_pass.hot.sum()),
        n_hot_reference=int(r_pass.hot.sum()) if r_pass is not None else 0,
        flare_distance_m=flare_distance_m,
        source_distance_m=(
            distance_to_mask_m(plume.mask, grid, *source_lonlat)
            if source_lonlat is not None
            else None
        ),
        surface_change=ground_change,
        reference_quality=reference.quality if reference is not None else None,
        skipped_references=reference.skipped if reference is not None else [],
        shape=shape,
        source_score=view.test.score if view is not None else None,
        rate_range=rate_range,
    )
