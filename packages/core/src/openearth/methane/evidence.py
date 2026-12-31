"""False-positive evidence checks for a methane detection — pure NumPy, mypy strict.

These are Kayrros-style physical sanity checks that a masked component behaves like
a real methane plume rather than a surface or reference artefact. Each returns a
statistic or a flag; none gates the pipeline this phase (flag-only).

  * ``b12_dimming_ok`` — a real plume *absorbs* in B12, so the target's single-pass
    ΔR = (c·R12 − R11)/R11 is negative inside the plume; an in-mask mean ΔR ≥ 0
    means the "plume" is driven by something else (Ehret et al. 2022 dimming sign).
  * ``surface_correlation`` — S2 methane plumes are essentially invisible in the
    visible bands; a mask that correlates with B4/B3/B2 tracks a surface feature.
  * ``surface_change`` — methane leaves B8A untouched and B11 nearly so; a mask over
    which they changed brightness between reference and target sits on changed ground
    (soot, a burn scar, water, new construction), which MBMP then reads as methane.
  * ``reference_quality`` — whether a reference pass shows the same scene as the target:
    does it cover it, and is neither clouded, shadowed or snowed over where the other is not.
  * ``chip_flags`` — per-chip validity: too few finite pixels, or a bright-blue
    cloud/haze proxy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

if TYPE_CHECKING:
    from collections.abc import Mapping

# ── Declared modeling constants (see docs/methane_methods.md §7) ──
# |point-biserial r| above this → the mask tracks a visible-band surface feature.
SURFACE_CORRELATION_CUT = 0.5
# |Δ ln reflectance| of B8A or B11 between reference and target, in-mask relative to
# the surrounding chip, above this → the ground under the mask changed.
SURFACE_CHANGE_CUT = 0.10
# Below this finite-pixel fraction a chip is too sparse to trust.
SPARSE_FINITE_FRACTION = 0.7
# A usable reference holds data for at least this fraction of the target's pixels …
REFERENCE_COVERAGE_MIN = 0.95
# … and at most this fraction of them looks different. Set on hand-labelled scene pairs and
# checked on 40 others (methods §7).
REFERENCE_CHANGED_MAX = 0.12
# A pixel looks different when B11 changed by about ±30 % relative to the scene (cloud,
# shadow, flood). The absolute step keeps snow and open water out: they are so dark in
# B11 that noise alone passes the relative one.
_CHANGED_B11_LOG = 0.30
_CHANGED_B11_ABS = 0.05
# … or when B2 changed by this much, scene-wide shift included: a chip that is all cloud
# or snow has no clear part left to compare with.
_CHANGED_B2_ABS = 0.10
# Half-width of the window around a given source that must pass on its own (1 km at 20 m):
# one cloud over the source ruins a run whose chip is otherwise clear.
_REFERENCE_SOURCE_PX = 50
# Above this share of blind ground "no plume" is not an answer (methods §7).
BLIND_FRACTION_MAX = 0.20
# Mean B2 (blue) TOA reflectance above this is a cloud/haze proxy.
CLOUDY_B2_MEAN = 0.25

_RING_PX = 3
# Pixels this close to the mask are left out of the surface-change background.
_CHANGE_GUARD_PX = 5
_CHANGE_BANDS = ("B8A", "B11")
_CONNECTIVITY_8 = np.ones((3, 3), dtype=bool)
_BLIND_BANDS = ("B4", "B3", "B2")


def b12_dimming_ok(delta_r_target: NDArray[np.float64], mask: NDArray[np.bool_]) -> bool:
    """True when the plume shows B12 dimming (in-mask mean target ΔR < 0).

    Returns True when there is nothing to assess (empty/all-NaN mask), so the
    ``not_b12_dimming`` flag never fires spuriously on an absent plume.
    """
    in_mask = delta_r_target[mask & np.isfinite(delta_r_target)]
    if in_mask.size == 0:
        return True
    return bool(np.mean(in_mask) < 0.0)


def _point_biserial(indicator: NDArray[np.float64], values: NDArray[np.float64]) -> float:
    """|Pearson r| between a 0/1 indicator and a continuous field (0 if degenerate)."""
    if indicator.size < 3:
        return 0.0
    if float(indicator.std()) == 0.0 or float(values.std()) == 0.0:
        return 0.0
    return abs(float(np.corrcoef(indicator, values)[0, 1]))


def surface_correlation(
    mask: NDArray[np.bool_],
    blind_bands: Mapping[str, NDArray[Any]],
    *,
    ring_px: int = _RING_PX,
) -> float:
    """Max |point-biserial r| between the mask indicator and each of B4/B3/B2.

    Evaluated over ``mask ∪ ring`` (the mask plus a *ring_px*-wide surrounding
    ring), with the indicator 1 on the mask and 0 on the ring. Returns 0.0 when
    the domain is degenerate.
    """
    if not mask.any():
        return 0.0
    ring = ndimage.binary_dilation(mask, structure=_CONNECTIVITY_8, iterations=ring_px) & ~mask
    if not ring.any():
        return 0.0
    domain = mask | ring
    best = 0.0
    for name in _BLIND_BANDS:
        band = np.asarray(blind_bands[name], dtype=np.float64)
        sel = domain & np.isfinite(band)
        if int(sel.sum()) < 3:
            continue
        indicator = mask[sel].astype(np.float64)
        best = max(best, _point_biserial(indicator, band[sel]))
    return best


def surface_change(
    mask: NDArray[np.bool_],
    target_bands: Mapping[str, NDArray[Any]],
    reference_bands: Mapping[str, NDArray[Any]],
) -> float:
    """Largest |Δ ln reflectance| (reference → target) under the mask, over B8A and B11.

    Each band's change is the in-mask median of ``ln(target / reference)`` minus the
    median outside the mask, so a scene-wide difference (sun angle, haze) cancels and
    0.10 means "≈ 10 % brighter or darker than the surroundings became". Returns 0.0
    when there is nothing to compare.
    """
    outside = ~ndimage.binary_dilation(mask, structure=_CONNECTIVITY_8, iterations=_CHANGE_GUARD_PX)
    largest = 0.0
    for name in _CHANGE_BANDS:
        target = np.asarray(target_bands[name], dtype=np.float64)
        reference = np.asarray(reference_bands[name], dtype=np.float64)
        usable = np.isfinite(target) & np.isfinite(reference) & (target > 0) & (reference > 0)
        inside_px, outside_px = usable & mask, usable & outside
        if not inside_px.any() or not outside_px.any():
            continue
        inside_change = np.median(np.log(target[inside_px] / reference[inside_px]))
        outside_change = np.median(np.log(target[outside_px] / reference[outside_px]))
        largest = max(largest, abs(float(inside_change - outside_change)))
    return largest


@dataclass(frozen=True)
class ReferenceQuality:
    """How well a reference pass matches the target scene (see :func:`reference_quality`)."""

    coverage: float  # fraction of the target's pixels the reference has data for
    changed_fraction: float  # fraction of the shared pixels that look different

    @property
    def complete(self) -> bool:
        return self.coverage >= REFERENCE_COVERAGE_MIN

    @property
    def matches(self) -> bool:
        return self.changed_fraction <= REFERENCE_CHANGED_MAX

    @property
    def usable(self) -> bool:
        return self.complete and self.matches

    @property
    def matching_share(self) -> float:
        """Fraction of the target's pixels with reference data that looks the same."""
        return self.coverage * (1.0 - self.changed_fraction)


def blind_pixels(
    target_omega: NDArray[np.float64],
    reference_omega: NDArray[np.float64],
    grid_ends: tuple[float, float],
) -> NDArray[np.bool_]:
    """Pixels where both passes clip at the same end of the LUT: their difference is 0."""
    blind = np.zeros(target_omega.shape, dtype=bool)
    for end in grid_ends:
        blind |= (target_omega == end) & (reference_omega == end)
    return blind


def blind_fraction(
    target_omega: NDArray[np.float64],
    reference_omega: NDArray[np.float64],
    grid_ends: tuple[float, float],
    source_rc: tuple[int, int] | None = None,
) -> float:
    """Share of the ground that shows nothing in an MBMP difference.

    Each pass is inverted on its own and clips at the ends of the LUT's ΔΩ grid. Where
    both passes sit on the same end the difference is exactly 0: gas above it was too thin
    to bring the target back into the grid. With *source_rc* only the 2 km around the
    source count. Without a single usable pixel the answer is 1: nothing can be seen there.
    """
    if source_rc is not None:
        row, col = source_rc
        half = _REFERENCE_SOURCE_PX
        window = (
            slice(max(0, row - half), row + half + 1),
            slice(max(0, col - half), col + half + 1),
        )
        target_omega, reference_omega = target_omega[window], reference_omega[window]
    seen = np.isfinite(target_omega) & np.isfinite(reference_omega)
    if not seen.any():
        return 1.0
    return float(blind_pixels(target_omega, reference_omega, grid_ends)[seen].mean())


def reference_quality(
    target_bands: Mapping[str, NDArray[Any]],
    reference_bands: Mapping[str, NDArray[Any]],
    source_rc: tuple[int, int] | None = None,
) -> ReferenceQuality:
    """Compare a reference pass with the target, pixel by pixel, in B11 and B2.

    Methane barely moves either band. The median B11 change over the chip is removed
    first, so a different sun angle cancels. With a *source_rc* the window around it is
    judged as well and the worse of the two values counts.

    Symmetric by construction: a cloud in the *target* fails every candidate alike, and
    the caller then keeps the least bad one.
    """
    target = np.asarray(target_bands["B11"], dtype=np.float64)
    reference = np.asarray(reference_bands["B11"], dtype=np.float64)
    blue_change = np.asarray(reference_bands["B2"], dtype=np.float64) - np.asarray(
        target_bands["B2"], dtype=np.float64
    )
    in_target = np.isfinite(target) & (target > 0)
    # Outside its swath or tile a scene reads 0, not NaN.
    shared = in_target & np.isfinite(reference) & (reference > 0)
    if not shared.any():
        return ReferenceQuality(coverage=0.0, changed_fraction=1.0)

    ratio = np.ones(target.shape)
    ratio[shared] = reference[shared] / target[shared]
    scene_ratio = float(np.median(ratio[shared]))
    changed_b11 = (np.abs(np.log(ratio / scene_ratio)) > _CHANGED_B11_LOG) & (
        np.abs(reference - target * scene_ratio) > _CHANGED_B11_ABS
    )
    changed = shared & (changed_b11 | (np.abs(blue_change) > _CHANGED_B2_ABS))

    windows: list[tuple[slice, slice]] = [(slice(None), slice(None))]
    if source_rc is not None:
        row, col = source_rc
        windows.append(
            (
                slice(max(row - _REFERENCE_SOURCE_PX, 0), row + _REFERENCE_SOURCE_PX + 1),
                slice(max(col - _REFERENCE_SOURCE_PX, 0), col + _REFERENCE_SOURCE_PX + 1),
            )
        )
    coverage, changed_fraction = 1.0, 0.0
    for window in windows:
        n_target, n_shared = int(in_target[window].sum()), int(shared[window].sum())
        if n_target == 0:
            continue  # the target has no data here either: nothing to hold against it
        coverage = min(coverage, n_shared / n_target)
        if n_shared > 0:
            changed_fraction = max(changed_fraction, float(changed[window].sum()) / n_shared)
    return ReferenceQuality(coverage=coverage, changed_fraction=changed_fraction)


def chip_flags(bands: Mapping[str, NDArray[Any]]) -> list[str]:
    """Per-chip validity flags: ``sparse_chip`` and/or ``cloudy_chip`` (or none)."""
    flags: list[str] = []
    b12 = np.asarray(bands["B12"], dtype=np.float64)
    # Outside its swath or tile a scene reads 0, not NaN.
    if b12.size and float((np.isfinite(b12) & (b12 > 0)).mean()) < SPARSE_FINITE_FRACTION:
        flags.append("sparse_chip")
    b2 = np.asarray(bands["B2"], dtype=np.float64)
    finite_b2 = b2[np.isfinite(b2)]
    if finite_b2.size and float(finite_b2.mean()) > CLOUDY_B2_MEAN:
        flags.append("cloudy_chip")
    return flags
