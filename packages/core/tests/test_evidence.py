"""False-positive evidence checks (Phase 9): dimming sign, surface correlation, chip flags."""

from __future__ import annotations

import numpy as np
import pytest

from openearth.methane.evidence import (
    SURFACE_CHANGE_CUT,
    SURFACE_CORRELATION_CUT,
    b12_dimming_ok,
    chip_flags,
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
