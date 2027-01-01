"""The source test: clean signal, plume-shaped score, outline (offline, synthetic ground)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import numpy as np
import pytest
from scipy import ndimage

from openearth.ee.pixels import GridSpec
from openearth.methane.ime import McParams, quantify
from openearth.methane.plume import detect_plume
from openearth.methane.retrieval import RetrievalChip
from openearth.methane.scenes import S2Scene
from openearth.methane.source_plume import (
    SOURCE_SCORE_MIN,
    SOURCE_SCORE_MIN_MARKED,
    SourcePlume,
    clean_signal,
    find_source_plume,
    outline_source_plume,
)
from openearth.methane.wind import ERA5_LAND_HOURLY_ID, WindSample

_N = 260
_SOURCE = (130, 120)
_WEST_WIND = (4.0, 0.0)  # blows toward +column
_SCENE = S2Scene("x", datetime(2024, 6, 1, 7, tzinfo=UTC), 1.0, 50, "Sentinel-2A", 30.0, 5.0)


def _grid(n: int = _N) -> GridSpec:
    return GridSpec(x0=54.0, y0=38.5, xscale=20 / 87_000, yscale=20 / 111_320, width=n, height=n)


def _ground(seed: int = 0) -> dict[str, np.ndarray]:
    """Bands that share a texture, each in its own strength, like bare ground."""
    rng = np.random.default_rng(seed)
    texture = ndimage.gaussian_filter(rng.normal(size=(_N, _N)), 4.0)
    own = ndimage.gaussian_filter(rng.normal(size=(_N, _N)), 3.0)
    texture, own = texture / texture.std(), own / own.std()
    level = {"B11": 0.45, "B12": 0.38, "B4": 0.3, "B3": 0.24, "B2": 0.18, "B8A": 0.38}
    share = {"B11": 0.06, "B12": 0.07, "B4": 0.05, "B3": 0.05, "B2": 0.04, "B8A": 0.05}
    bands = {b: level[b] * np.exp(share[b] * texture) for b in level}
    bands["B12"] = bands["B12"] * np.exp(0.03 * own)  # seen on every day, by B12 alone
    return bands


def _day(
    seed: int, *, signal: np.ndarray | None = None, flare: tuple[int, int] | None = None
) -> RetrievalChip:
    """One overpass over the same ground: noise, and optionally gas or a lit flare."""
    rng = np.random.default_rng(seed)
    bands = {b: v * np.exp(rng.normal(0.0, 0.005, v.shape)) for b, v in _ground().items()}
    if signal is not None:
        bands["B12"] = bands["B12"] * np.exp(-signal)
    if flare is not None:
        rows, cols = np.indices((_N, _N))
        away = np.hypot(rows - flare[0], cols - flare[1])
        bands["B12"] = bands["B12"] + 3.0 * np.exp(-0.5 * (away / 1.2) ** 2) + 0.15 / (1 + away)
    return RetrievalChip(
        scene=_SCENE, grid=_grid(), bands={b: v.astype(np.float32) for b, v in bands.items()}
    )


def _plume(peak: float, source: tuple[int, int] = _SOURCE, direction: float = 0.0) -> np.ndarray:
    rows, cols = np.indices((_N, _N)).astype(float)
    dy, dx = rows - source[0], cols - source[1]
    along = dx * np.cos(direction) + dy * np.sin(direction)
    across = -dx * np.sin(direction) + dy * np.cos(direction)
    width = 1.5 + 0.15 * np.clip(along, 0.0, None)
    shape = np.exp(-0.5 * (across / width) ** 2 - np.clip(along, 0.0, None) / 25.0)
    return np.where(along >= 0, peak * shape, 0.0)


def _days(**first: object) -> list[RetrievalChip]:
    return [_day(10, **first), *(_day(seed) for seed in (11, 12, 13, 14))]  # type: ignore[arg-type]


def _test(
    signal: np.ndarray, wind: tuple[float, float] = _WEST_WIND, source: tuple[int, int] = _SOURCE
) -> SourcePlume:
    result = find_source_plume(signal, source, *wind)
    assert result is not None
    return result


def test_the_clean_signal_keeps_the_gas_and_loses_the_ground() -> None:
    gas = _plume(0.08)
    signal = clean_signal(_day(1, signal=gas), _days(), _SOURCE)
    core = gas > 0.02
    assert signal[core].sum() == pytest.approx(gas[core].sum(), rel=0.07)
    # The ground varies by 7 % in B12. What is left is little more than the noise of one day.
    assert np.nanstd(signal[gas < 0.001]) < 0.009


def test_a_faint_plume_is_found_and_outlined_where_the_mask_rule_sees_speckle() -> None:
    gas = _plume(0.012)
    signal = clean_signal(_day(1, signal=gas), _days(), _SOURCE)
    assert detect_plume(signal, _grid(), source_rc=_SOURCE).source_hit is not True
    test = _test(signal)
    assert test.found(marked=False)
    mask = outline_source_plume(test, _grid())
    assert mask.source_hit is True
    inside = gas > 0.1 * gas.max()
    assert (mask.mask & inside).sum() > 0.6 * mask.n_pixels


def test_ground_without_gas_gives_no_plume() -> None:
    scores = [_test(clean_signal(_day(s), _days(), _SOURCE)).score for s in range(1, 9)]
    assert max(scores) < 3.5


def test_a_plume_against_the_wind_does_not_count() -> None:
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    assert _test(signal, (4.0, 0.0)).found(marked=False)
    assert not _test(signal, (-4.0, 0.0)).found(marked=False)
    # The wind is the one toward north and east: rows grow southward.
    north = clean_signal(_day(1, signal=_plume(0.03, direction=-np.pi / 2)), _days(), _SOURCE)
    assert _test(north, (0.0, 4.0)).found(marked=False)
    assert not _test(north, (0.0, -4.0)).found(marked=False)


def _changed_ground(seed: int) -> np.ndarray:
    """B12 darkened in patches here and there, one of them over the source: wet salt flats."""
    rng = np.random.default_rng(seed)
    rows, cols = np.indices((_N, _N))
    centres = [(_SOURCE[0] + 5, _SOURCE[1] - 4), *rng.integers(0, _N, (14, 2)).tolist()]
    dark = np.zeros((_N, _N))
    for row, col in centres:
        dark += 0.12 * np.exp(-0.5 * (np.hypot(rows - row, cols - col) / rng.uniform(8, 16)) ** 4)
    return dark


def test_ground_that_changed_in_patches_is_rarely_taken_for_a_plume() -> None:
    taken = 0
    for seed in range(8):
        signal = clean_signal(_day(1, signal=_changed_ground(seed)), _days(), _SOURCE)
        mask = detect_plume(signal, _grid(), source_rc=_SOURCE)
        assert mask.source_hit is True  # the mask rule alone marks every one of them
        assert mask.n_pixels > 700
        taken += _test(signal).found(marked=False)
    # Not never: a patch whose edge happens to follow the wind still passes.
    assert taken <= 2


def test_the_glow_of_a_flare_on_a_reference_day_is_not_gas() -> None:
    # Two days of three: a median alone does not remove it.
    lit = [_day(s, flare=_SOURCE) for s in (10, 11)]
    signal = clean_signal(_day(1), [*lit, _day(12)], _SOURCE)
    near = np.hypot(*(np.indices((_N, _N)) - np.array(_SOURCE)[:, None, None])) < 8
    assert np.nanmean(signal[near]) == pytest.approx(0.0, abs=0.004)
    assert not _test(signal).found(marked=False)


def test_a_flare_on_the_target_day_is_left_out() -> None:
    signal = clean_signal(_day(1, flare=_SOURCE), _days(), _SOURCE)
    assert np.isnan(signal[_SOURCE])
    assert np.isfinite(signal[_SOURCE[0] + 40, _SOURCE[1] + 40])


def test_nothing_is_judged_without_data_at_the_source_or_on_a_small_chip() -> None:
    signal = clean_signal(_day(1), _days(), _SOURCE)
    hole = signal.copy()
    hole[_SOURCE[0] - 14 : _SOURCE[0] + 15, _SOURCE[1] - 14 : _SOURCE[1] + 15] = np.nan
    assert find_source_plume(hole, _SOURCE, *_WEST_WIND) is None
    assert find_source_plume(signal[:60, :60], (30, 30), *_WEST_WIND) is None
    assert find_source_plume(np.zeros((_N, _N)), _SOURCE, *_WEST_WIND) is None


@pytest.mark.parametrize("source", [(20, 25), (238, 130), (130, 20)])
def test_a_source_near_the_edge_is_judged_at_its_own_place(source: tuple[int, int]) -> None:
    gas = _plume(0.04, source)
    test = _test(clean_signal(_day(1, signal=gas), _days(), source), source=source)
    assert test.found(marked=False)
    rows, cols = np.nonzero(outline_source_plume(test, _grid()).mask)
    assert np.hypot(rows - source[0], cols - source[1]).min() < 4
    assert cols.mean() > source[1]


def test_the_outline_shrinks_with_the_threshold_and_stays_downwind() -> None:
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    # Something as dark elsewhere must not be drawn in.
    signal[20:40, 20:40] += 0.1
    signal[120:140, 60:80] += 0.1
    test = _test(signal)
    sizes = []
    for k in (1.5, 2.0, 2.5):
        mask = outline_source_plume(test, _grid(), k_sigma=k)
        sizes.append(mask.n_pixels)
        assert np.nonzero(mask.mask)[1].min() >= _SOURCE[1] - 6
    assert sizes == sorted(sizes, reverse=True)
    assert sizes[-1] > 20


def test_pieces_that_do_not_touch_the_source_count_as_linked() -> None:
    gas = _plume(0.05)
    gas[:, : _SOURCE[1] + 8] = 0.0  # nothing over the first 160 m
    test = _test(clean_signal(_day(1, signal=gas), _days(), _SOURCE))
    mask = outline_source_plume(test, _grid())
    assert mask.n_pixels > 0
    assert mask.source_hit is True
    assert mask.source_linked


def test_the_rate_follows_a_given_outline_at_every_threshold() -> None:
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    test = _test(signal)
    asked: list[float] = []

    def draw(k: float):  # type: ignore[no-untyped-def]
        asked.append(k)
        return outline_source_plume(test, _grid(), k_sigma=k)

    wind = WindSample.from_uv(_SCENE.time, *_WEST_WIND, ERA5_LAND_HOURLY_ID)
    estimate, mask = quantify(
        signal, _grid(), wind, 1.0, source_rc=_SOURCE, outline=draw, mc=McParams(n=50)
    )
    assert asked == [2.0, 1.5, 1.75, 2.0, 2.25, 2.5]
    assert mask.n_pixels == outline_source_plume(test, _grid()).n_pixels
    assert estimate.mask_npx_by_k["2"] == mask.n_pixels
    assert estimate.q_kg_h > 0


def test_less_is_enough_where_the_mask_rule_marks_the_source_too() -> None:
    test = _test(clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE))
    between = replace(test, score=(SOURCE_SCORE_MIN + SOURCE_SCORE_MIN_MARKED) / 2)
    assert between.found(marked=True)
    assert not between.found(marked=False)


def test_in_calm_air_the_wind_direction_counts_for_less() -> None:
    """A strong plume against a wind of 0.7 m/s was scored −2: the direction was wrong, not it."""
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    assert not _test(signal, (-4.0, 0.0)).found(marked=False)
    assert _test(signal, (-0.7, 0.0)).found(marked=False)
