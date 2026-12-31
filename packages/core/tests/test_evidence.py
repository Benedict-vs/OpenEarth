"""False-positive evidence checks (Phase 9): dimming sign, surface correlation, chip flags."""

from __future__ import annotations

import numpy as np
import pytest

from openearth.methane.conversion import (
    forward_signal,
    invert_fractional_signal,
    load_mask_lut,
)
from openearth.methane.evidence import (
    SURFACE_CHANGE_CUT,
    SURFACE_CORRELATION_CUT,
    b12_dimming_ok,
    blind_fraction,
    chip_flags,
    reference_quality,
    surface_change,
    surface_correlation,
)


def _mask(shape: tuple[int, int]) -> np.ndarray:
    m = np.zeros(shape, dtype=bool)
    m[4:8, 4:8] = True
    return m


def test_b12_dimming_ok_sign() -> None:
    shape = (12, 12)
    mask = _mask(shape)
    dimming = np.full(shape, 0.01)
    dimming[mask] = -0.05  # a real plume absorbs → negative in-mask ΔR
    assert b12_dimming_ok(dimming, mask)

    brightening = np.full(shape, 0.01)
    brightening[mask] = 0.05  # non-negative in-mask → not a plume
    assert not b12_dimming_ok(brightening, mask)


def test_b12_dimming_ok_empty_mask_is_ok() -> None:
    shape = (6, 6)
    empty = np.zeros(shape, dtype=bool)
    assert b12_dimming_ok(np.full(shape, 0.05), empty)  # nothing to assess → ok


def test_surface_correlation_flags_visible_feature() -> None:
    shape = (16, 16)
    mask = _mask(shape)
    # A band that is bright exactly where the mask is → strong correlation.
    visible = np.zeros(shape)
    visible[mask] = 0.5
    r = surface_correlation(mask, {"B4": visible, "B3": np.zeros(shape), "B2": np.zeros(shape)})
    assert r > SURFACE_CORRELATION_CUT
    # Perfectly separable indicator vs band; float summation order is
    # platform-dependent, so compare within machine epsilon rather than exactly.
    assert r == pytest.approx(1.0)


def test_surface_correlation_rgb_invisible_plume_is_low() -> None:
    rng = np.random.default_rng(1)
    shape = (16, 16)
    mask = _mask(shape)
    noise = {b: rng.uniform(0.1, 0.11, shape) for b in ("B4", "B3", "B2")}
    assert surface_correlation(mask, noise) < SURFACE_CORRELATION_CUT


def test_surface_correlation_empty_mask_is_zero() -> None:
    shape = (8, 8)
    empty = np.zeros(shape, dtype=bool)
    bands = {b: np.ones(shape) for b in ("B4", "B3", "B2")}
    assert surface_correlation(empty, bands) == 0.0


def test_chip_flags() -> None:
    shape = (10, 10)
    clean = {"B12": np.full(shape, 0.3), "B2": np.full(shape, 0.1)}
    assert chip_flags(clean) == []

    sparse = {
        "B12": np.where(np.arange(100).reshape(shape) < 40, 0.3, np.nan),
        "B2": np.full(shape, 0.1),
    }
    assert "sparse_chip" in chip_flags(sparse)

    cloudy = {"B12": np.full(shape, 0.3), "B2": np.full(shape, 0.4)}
    assert "cloudy_chip" in chip_flags(cloudy)


# ── surface_change ──


def _swir_chip(shape: tuple[int, int], level: float = 0.3) -> dict[str, np.ndarray]:
    noise = np.random.default_rng(3).normal(1.0, 0.01, shape)
    return {"B8A": level * noise, "B11": 1.2 * level * noise, "B12": level * noise}


def test_surface_change_sees_soot_but_not_methane_or_haze() -> None:
    shape = (40, 40)
    mask = np.zeros(shape, dtype=bool)
    mask[15:25, 15:25] = True
    reference = _swir_chip(shape)

    # Methane absorbs in B12 only (here 20 %); a scene-wide brightening is not local.
    plume = {name: band * 1.15 for name, band in reference.items()}
    plume["B12"] = np.where(mask, plume["B12"] * 0.8, plume["B12"])
    assert surface_change(mask, plume, reference) == pytest.approx(0.0, abs=1e-9)

    # Soot darkens the ground under the mask in every band.
    soot = {name: np.where(mask, band * 0.7, band) for name, band in reference.items()}
    change = surface_change(mask, soot, reference)
    assert change == pytest.approx(-np.log(0.7), abs=1e-9)
    assert change > SURFACE_CHANGE_CUT


def test_surface_change_without_comparable_pixels_is_zero() -> None:
    shape = (40, 40)
    reference = _swir_chip(shape)
    empty = np.zeros(shape, dtype=bool)
    assert surface_change(empty, reference, reference) == 0.0
    mask = empty.copy()
    mask[15:25, 15:25] = True
    masked = {name: np.where(mask, np.nan, band) for name, band in reference.items()}
    assert surface_change(mask, masked, reference) == 0.0


# ── reference_quality ──


def _scene_pair(shape: tuple[int, int] = (200, 200)) -> tuple[dict[str, np.ndarray], ...]:
    """Target and reference of the same desert: textured ground, slightly different sun."""
    texture = np.random.default_rng(5).normal(1.0, 0.05, shape)
    target = {"B2": 0.18 * texture, "B11": 0.40 * texture}
    return target, {name: band * 1.05 for name, band in target.items()}


def test_reference_quality_accepts_the_same_ground_under_another_sun() -> None:
    target, reference = _scene_pair()
    quality = reference_quality(target, reference)
    assert quality.usable
    assert quality.coverage == 1.0
    assert quality.changed_fraction == 0.0


@pytest.mark.parametrize("missing", [0.0, np.nan], ids=["zeros", "nan"])
def test_reference_quality_sees_a_tile_edge(missing: float) -> None:
    target, reference = _scene_pair()
    for band in reference.values():
        band[:, 26:] = missing  # the libya-sirte case: 13 % of the chip has data
    quality = reference_quality(target, reference)
    assert quality.coverage == pytest.approx(0.13)
    assert not quality.complete
    assert quality.matches  # what is there looks the same


def test_reference_quality_sees_cloud_shadow_and_full_cloud() -> None:
    target, reference = _scene_pair()
    shadow = {name: band.copy() for name, band in reference.items()}
    for band in shadow.values():
        band[:, :60] *= 0.6
    assert reference_quality(target, shadow).changed_fraction == pytest.approx(0.30, abs=0.02)

    # All cloud: every pixel shifts alike, so only the absolute blue step can see it.
    overcast = {"B2": np.full((200, 200), 0.45), "B11": reference["B11"] * 1.1}
    quality = reference_quality(target, overcast)
    assert quality.changed_fraction == 1.0
    assert not quality.usable


def test_reference_quality_ignores_noise_on_dark_snow_and_water() -> None:
    rng = np.random.default_rng(7)
    shape = (100, 100)
    target = {"B2": np.full(shape, 0.12), "B11": rng.uniform(0.005, 0.03, shape)}
    reference = {"B2": np.full(shape, 0.13), "B11": rng.uniform(0.005, 0.03, shape)}
    assert reference_quality(target, reference).usable


def test_reference_quality_judges_the_source_window_on_its_own() -> None:
    target, reference = _scene_pair((400, 400))
    reference["B2"][:60, :60] += 0.3  # one cloud, 2 % of the chip
    assert reference_quality(target, reference).usable
    assert not reference_quality(target, reference, source_rc=(20, 20)).usable
    assert reference_quality(target, reference, source_rc=(300, 300)).usable


def test_reference_quality_without_shared_pixels() -> None:
    target, reference = _scene_pair()
    empty = {name: np.zeros_like(band) for name, band in reference.items()}
    quality = reference_quality(target, empty)
    assert quality.coverage == 0.0
    assert not quality.usable


def test_chip_flags_counts_zeros_outside_the_swath_as_missing() -> None:
    b12 = np.full((10, 10), 0.3)
    b12[:, 5:] = 0.0
    assert "sparse_chip" in chip_flags({"B12": b12, "B2": np.full((10, 10), 0.1)})


def test_blind_fraction_counts_pixels_on_the_same_grid_end() -> None:
    target = np.array([[-0.5, -0.5, 0.1, 3.0, np.nan]])
    reference = np.array([[-0.5, 0.2, 0.1, 3.0, -0.5]])  # equal but inside the grid is not blind
    assert blind_fraction(target, reference, (-0.5, 3.0)) == pytest.approx(0.5)


def test_blind_fraction_looks_around_the_source() -> None:
    target = np.zeros((200, 200))
    target[:, :60] = -0.5
    assert blind_fraction(target, target, (-0.5, 3.0), (100, 150)) == 0.0
    assert blind_fraction(target, target, (-0.5, 3.0), (100, 20)) > 0.8


def test_ground_without_a_usable_pixel_counts_as_blind() -> None:
    nothing = np.full((5, 5), np.nan)
    assert blind_fraction(nothing, np.zeros((5, 5)), (-0.5, 3.0)) == 1.0


def test_a_plume_over_too_bright_ground_is_weakened_or_vanishes() -> None:
    lut = load_mask_lut()
    omega, signal = forward_signal(lut, "Sentinel-2A", 2.3)
    columns = np.array([0.3, 1.2])
    ground = np.full(2, 0.06)
    with_gas = (1.0 + ground) * (1.0 + np.interp(columns, omega, signal)) - 1.0
    target = invert_fractional_signal(with_gas, lut, "Sentinel-2A", 2.3)
    reference = invert_fractional_signal(ground, lut, "Sentinel-2A", 2.3)
    assert target - reference == pytest.approx([0.0, 0.6], abs=0.02)
    # Only the pixel whose plume vanished is counted.
    assert blind_fraction(target, reference, (float(omega[0]), float(omega[-1]))) == 0.5
