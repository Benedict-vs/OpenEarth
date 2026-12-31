"""The plume-shaped test at a known source (offline, synthetic fields)."""

from __future__ import annotations

import numpy as np
import pytest

from openearth.methane.shape import ShapeEvidence, shape_evidence

_SHAPE = (220, 220)
_SOURCE = (110, 110)


def _noise(seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, 0.1, _SHAPE)


def _judge(
    field: np.ndarray, u_ms: float, v_ms: float, source: tuple[int, int] = _SOURCE
) -> ShapeEvidence:
    evidence = shape_evidence(field, source, u_ms, v_ms)
    assert evidence is not None
    return evidence


def _plume(direction_deg: float, peak: float) -> np.ndarray:
    """A plume from the source; *direction_deg* counts from east toward north."""
    rows, cols = np.indices(_SHAPE)
    east, north = cols - _SOURCE[1], _SOURCE[0] - rows
    angle = np.radians(direction_deg)
    along = east * np.cos(angle) + north * np.sin(angle)
    across = -east * np.sin(angle) + north * np.cos(angle)
    width = 1.5 + 0.2 * np.clip(along, 0, None)
    return np.where(
        along >= 0, peak * np.exp(-0.5 * (across / width) ** 2) * np.exp(-along / 25.0), 0.0
    )


def test_sees_a_plume_too_faint_for_single_pixels() -> None:
    # The peak is 1.2 sigma: the 2-sigma mask rule has nothing solid to hold on to.
    evidence = _judge(_noise() + _plume(90.0, 0.12), 0.0, 3.0)
    assert evidence.plume_like


@pytest.mark.parametrize("seed", range(6))
def test_noise_alone_is_not_plume_like(seed: int) -> None:
    evidence = _judge(_noise(seed), 2.0, 2.0)
    assert not evidence.plume_like


def test_a_plume_against_the_wind_does_not_count() -> None:
    field = _noise() + _plume(90.0, 0.12)  # blows north
    downwind = _judge(field, 0.0, 3.0)
    upwind = _judge(field, 0.0, -3.0)
    assert upwind.score < downwind.score
    assert not upwind.plume_like


def test_visible_rate_grows_with_noise_and_wind() -> None:
    def rates(field: np.ndarray, u_ms: float) -> np.ndarray:
        evidence = _judge(field, u_ms, 0.0)
        return np.array([evidence.q50_t_h, evidence.q90_t_h], dtype=float)

    base = rates(_noise(), 2.5)
    assert base[0] < base[1]
    np.testing.assert_allclose(rates(2.0 * _noise(), 2.5), 2.0 * base)
    np.testing.assert_allclose(rates(_noise(), 5.0), 2.0 * base)


def test_no_visible_rate_in_strong_wind_but_still_a_score() -> None:
    evidence = _judge(_noise() + _plume(0.0, 0.12), 8.0, 0.0)
    assert evidence.plume_like
    assert evidence.q50_t_h is None
    assert evidence.q90_t_h is None


def test_a_source_at_the_edge_and_missing_pixels_are_handled() -> None:
    field = _noise()
    field[:40, :40] = np.nan
    evidence = _judge(field, 3.0, 0.0, source=(1, 218))
    assert np.isfinite(evidence.score)


def test_no_judgement_without_spread_or_on_a_small_chip() -> None:
    assert shape_evidence(np.zeros(_SHAPE), _SOURCE, 3.0, 0.0) is None
    assert shape_evidence(_noise()[:60, :60], (30, 30), 3.0, 0.0) is None
