"""The range for a rate at a known source, measured on UNEP's plumes (methods §8.13)."""

from __future__ import annotations

from dataclasses import fields, replace

import numpy as np
import pytest

from openearth.methane.constants import M_CH4_KG_PER_MOL
from openearth.methane.ime import EmissionEstimate
from openearth.methane.rate_range import (
    _COEFFICIENTS,
    RateRange,
    mark_darkness,
    source_rate_range,
)

_NOISE = 0.02
_LENGTH_M = 500.0


def _emission(rate_t_h: float, darkness: float = 3.0) -> EmissionEstimate:
    """A rate on a mark whose mean ΔΩ is *darkness* times the noise."""
    return EmissionEstimate(
        q_kg_h=rate_t_h * 1000,
        q_sigma_kg_h=0.4 * rate_t_h * 1000,
        percentiles={},
        histogram={"edges": [], "counts": []},
        ime_kg=darkness * _NOISE * _LENGTH_M**2 * M_CH4_KG_PER_MOL,
        l_m=_LENGTH_M,
        u_eff_ms=1.5,
        u10_ms=3.0,
        sigma_u10_ms=1.5,
        wind_from_deg=0.0,
        n_mc=500,
        sigma_noise_delta_omega=_NOISE,
    )


def _factors(rate_t_h: float, darkness: float = 3.0) -> list[float]:
    found = source_rate_range(_emission(rate_t_h, darkness))
    assert found is not None
    return [getattr(found, f.name) / (rate_t_h * 1000) for f in fields(RateRange)]


def test_darkness_is_the_mean_signal_over_the_noise() -> None:
    assert mark_darkness(_emission(12.0, darkness=4.2)) == pytest.approx(4.2)


def test_the_range_is_the_fitted_quantiles_at_this_rate_and_darkness() -> None:
    """Worked out by hand at 20 t/h, where the darkness counts in full."""
    terms = np.array([1.0, np.log(20.0), np.log(2.0), np.log(6.0) - 1.0])
    by_hand = [float(np.exp(np.dot(row, terms))) for row in _COEFFICIENTS.values()]
    assert _factors(20.0, darkness=6.0) == pytest.approx(by_hand)


@pytest.mark.parametrize(
    ("rate", "darkness", "expected"),
    [
        (1.0, 3.0, (0.562, 0.697, 2.155, 4.084)),
        (5.0, 3.0, (1.345, 2.224, 6.650, 9.568)),
        (6.0, 10.0, (1.241, 2.095, 7.513, 10.50)),
        (10.0, 3.0, (1.860, 3.470, 10.79, 13.79)),
        (12.0, 1.8, (3.121, 5.895, 12.91, 16.38)),
        (20.0, 2.0, (5.631, 10.40, 20.78, 26.05)),
        (20.0, 8.0, (1.317, 2.207, 19.85, 25.31)),
        (30.0, 0.5, (11.70, 21.59, 30.57, 37.86)),  # as at a darkness of 1.5
        (40.0, 5.0, (4.494, 7.513, 38.38, 47.93)),
        (58.0, 14.0, (2.265, 3.457, 52.39, 65.70)),
    ],
)
def test_the_ranges_are_those_that_were_tested(
    rate: float, darkness: float, expected: tuple[float, ...]
) -> None:
    """In t/h. What methods §8.13 found holds for this fit only: another one needs its own test."""
    assert [f * rate for f in _factors(rate, darkness)] == pytest.approx(expected, rel=1e-3)


@pytest.mark.parametrize("rate", [0.1, 0.7, 2.0, 5.0, 10.0, 20.0, 60.0, 400.0])
@pytest.mark.parametrize("darkness", [0.3, 2.0, 4.0, 9.0, 40.0])
def test_the_four_ends_never_cross(rate: float, darkness: float) -> None:
    p05, p16, p84, p95 = _factors(rate, darkness)
    assert 0 < p05 < p16 < p84 < p95


def test_a_large_rate_usually_reads_too_high_and_a_small_one_does_not() -> None:
    """The ± of the Monte Carlo lies around every rate alike, which is what was wrong."""
    _, low, high, _ = _factors(3.0)
    assert 0.75 < np.sqrt(low * high) < 1.0
    _, low, high, _ = _factors(30.0)
    assert np.sqrt(low * high) < 0.65
    assert high < 1.1


def test_a_darker_mark_widens_the_range_of_a_large_rate_only() -> None:
    """Ground that darkened along with the gas makes a small plume look large, and very dark."""
    clear, dark = _factors(30.0, darkness=2.0), _factors(30.0, darkness=8.0)
    assert dark[1] < 0.3 * clear[1]
    assert dark[2] == pytest.approx(clear[2], rel=0.1)
    assert _factors(4.0, darkness=8.0) == pytest.approx(_factors(4.0, darkness=2.0))


def test_beyond_the_plumes_it_was_measured_on_the_factor_stays() -> None:
    assert _factors(400.0, 40.0) == pytest.approx(_factors(60.0, 15.0))
    assert _factors(0.1, 0.3) == pytest.approx(_factors(0.7, 1.5))


@pytest.mark.parametrize(
    "missing",
    [
        {"q_kg_h": float("nan")},
        {"l_m": 0.0},
        {"sigma_noise_delta_omega": float("nan")},
        {"ime_kg": -1.0},
    ],
)
def test_no_range_without_the_numbers_it_needs(missing: dict[str, float]) -> None:
    assert source_rate_range(replace(_emission(5.0), **missing)) is None  # type: ignore[arg-type]
