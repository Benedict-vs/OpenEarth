"""The source test: clean signal, plume-shaped score, outline (offline, synthetic ground)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from scipy import ndimage

from openearth.ee.pixels import GridSpec
from openearth.geometry import BBox
from openearth.methane import detect as detect_mod
from openearth.methane.conversion import forward_signal, invert_fractional_signal, load_lut
from openearth.methane.detect import DetectionResult, analyze
from openearth.methane.flare import nhi_hot_mask
from openearth.methane.ime import McParams, ime_kg, plume_length_m, quantify, u_eff_ms
from openearth.methane.plume import PlumeMask, detect_plume
from openearth.methane.retrieval import RetrievalChip
from openearth.methane.scenes import S2Scene
from openearth.methane.source_plume import (
    SourcePlume,
    _flare_halo,
    _over_local_noise,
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


def test_a_gap_on_a_brighter_day_leaves_no_step() -> None:
    """The gap is filled from the other days, which may be lit differently as a whole."""
    days = _days()
    bright = {**days[0].bands, "B12": days[0].bands["B12"] * 1.2}
    gap = np.zeros((_N, _N), dtype=bool)
    gap[110:150, 100:160] = True
    days[0] = replace(days[0], bands={b: np.where(gap, 0.0, v) for b, v in bright.items()})
    signal = clean_signal(_day(1), days, _SOURCE)
    assert np.nanmean(signal[gap]) == pytest.approx(np.nanmean(signal[~gap]), abs=0.001)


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


@pytest.mark.parametrize(
    ("score", "marked", "found"),
    [(2.99, True, False), (3.0, True, True), (3.99, False, False), (4.0, False, True)],
)
def test_less_is_enough_where_the_mask_rule_marks_the_source_too(
    score: float, marked: bool, found: bool
) -> None:
    """The two bars of the version that was tested on unused scenes (methods §8.12)."""
    test = _test(clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE))
    assert replace(test, score=score).found(marked=marked) is found


def test_in_calm_air_the_wind_direction_counts_for_less() -> None:
    """A strong plume against a wind of 0.7 m/s was scored −2: the direction was wrong, not it."""
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    assert not _test(signal, (-4.0, 0.0)).found(marked=False)
    assert _test(signal, (-0.7, 0.0)).found(marked=False)


def test_a_plume_off_the_wind_loses_half_its_own_score_from_2_m_s_on() -> None:
    """Below, "the other directions" are those away from the plume, not from the wind. The step is
    part of the version that was tested, and a known weakness of it (methods §3)."""
    signal = clean_signal(_day(1, signal=_plume(0.03)), _days(), _SOURCE)
    north = np.array([np.cos(np.radians(75)), np.sin(np.radians(75))])
    below, above = (_test(signal, tuple(speed * north)).score for speed in (1.95, 2.05))
    assert below > 1.5 * above


def test_ground_that_is_quieter_than_most_does_not_count_double() -> None:
    signal = np.random.default_rng(2).normal(0.0, 0.01, (_N, _N))
    signal[:, :100] *= 0.05
    snr = _over_local_noise(signal)
    # Twenty times quieter, but the noise is never taken for less than half the scene's.
    assert np.std(snr[60:200, 20:60]) < 0.4
    assert np.std(snr[60:200, 180:]) == pytest.approx(1.0, abs=0.2)


# What the version tested in methods §8.12 says about fixed scenes: score, direction, length,
# start, pixels of three outlines (k, smallest piece) and the area of the first. Any change of
# the signal, the templates or the outline moves it, and then needs a new test on real scenes.
_Row = tuple[float, float, int, tuple[int, int], tuple[int, int, int], int]
_TESTED: dict[str, _Row] = {
    "east": (18.5698, 0.0, 25, (125, 122), (1308, 864, 1067), 524091),
    "corner": (27.8475, 1.1781, 50, (17, 26), (1850, 1264, 1559), 741260),
    "calm": (13.6177, 3.927, 25, (124, 121), (1011, 637, 765), 405089),
    "lower edge": (21.0057, 5.1051, 50, (228, 125), (1330, 828, 1061), 532906),
    "off the wind": (14.7122, 1.1781, 25, (126, 119), (1653, 1110, 1360), 662326),
    "gap in the image": (18.4421, 0.0, 50, (125, 117), (1304, 859, 997), 522488),
    "bright far edge": (0.292, 3.927, 10, (126, 1), (16, 8, 0), 6411),
}


def _fixed_scene(name: str) -> tuple[np.ndarray, tuple[int, int], tuple[float, float]]:
    plumes = {
        "east": (_SOURCE, 0.0, 0.03, (4.0, 0.0)),
        "corner": ((20, 25), 1.0, 0.05, (2.0, -3.0)),
        "calm": (_SOURCE, -2.2, 0.02, (-1.0, 1.2)),
        "lower edge": ((238, 130), -1.2, 0.03, (3.0, 2.0)),
        "off the wind": (_SOURCE, 1.3, 0.05, (3.5, 0.0)),
    }
    if name in plumes:
        source, direction, peak, wind = plumes[name]
        target = _day(1, signal=_plume(peak, source, direction))
        return clean_signal(target, _days(), source), source, wind
    if name == "gap in the image":
        target = _day(1, signal=_plume(0.03))
        bands = {b: np.where(np.arange(_N) < 90, 0.0, v) for b, v in target.bands.items()}
        return clean_signal(replace(target, bands=bands), _days(), _SOURCE), _SOURCE, _WEST_WIND
    source = (130, 3)  # dark at the far side must not wrap round to the source at this one
    signal = clean_signal(_day(1), _days(), source)
    signal[120:140, 245:] += 0.1
    return signal, source, (-4.0, 0.0)


@pytest.mark.parametrize("name", _TESTED)
def test_the_tested_version_is_unchanged(name: str) -> None:
    signal, source, wind = _fixed_scene(name)
    test = _test(signal, wind, source)
    score, direction, length, start, pixels, area = _TESTED[name]
    assert test.score == pytest.approx(score, abs=2e-3)
    assert test.direction == pytest.approx(direction, abs=1e-3)
    assert (test.length_px, test.start) == (length, start)
    outlines = [
        outline_source_plume(test, _grid(), k_sigma=k, min_area_px=smallest)
        for k, smallest in ((1.5, 5), (2.5, 5), (2.0, 40))
    ]
    # A few pixels of room for the last digit on another machine.
    assert [o.n_pixels for o in outlines] == pytest.approx(pixels, abs=3)
    assert outlines[0].area_m2 == pytest.approx(area, rel=0.01)


def test_every_flare_gets_its_own_glow() -> None:
    """Drawn one by one in a corner of the image: the same as over the whole of it."""
    rng = np.random.default_rng(4)
    day = _day(1)
    b11, b12 = day.bands["B11"].copy(), day.bands["B12"].copy()
    lit = [(0, 0), (259, 259), (3, 250), *rng.integers(0, _N, (40, 2)).tolist()]
    for row, col in lit:
        b11[row : row + 2, col : col + 2] = 0.9
        b12[row : row + 2, col : col + 2] = rng.uniform(1.2, 9.0)
    day = replace(day, bands={**day.bands, "B11": b11, "B12": b12})
    rows, cols = np.indices((_N, _N))
    labels, n = ndimage.label(
        nhi_hot_mask(day.bands, _SCENE.spacecraft, dilate=False), np.ones((3, 3))
    )
    assert n > 30
    whole = np.zeros((_N, _N), dtype=bool)
    excess = np.clip(b12 - b11 / 2.5, 0.0, None)
    for i in range(1, n + 1):
        row, col = np.argwhere(labels == i).mean(axis=0)
        radius = min(2.0 + 4.0 * np.sqrt(excess[labels == i].sum()), 25.0)
        whole |= (rows - row) ** 2 + (cols - col) ** 2 <= radius**2
    np.testing.assert_array_equal(_flare_halo(day), whole)


# ── Inside the analysis ──


def _analyze(
    monkeypatch: pytest.MonkeyPatch,
    *,
    target: dict[str, np.ndarray] | None = None,
    peak: float = 1.5,
    source: tuple[int, int] = _SOURCE,
    **options: object,
) -> tuple[DetectionResult, list[RetrievalChip], np.ndarray]:
    """A 2C image with a plume toward the north-east, and five days under another sun.

    Returns the result, the target and the days, and the gas (ΔΩ, *peak* at the source)."""
    lut = load_lut()
    scene = replace(
        _SCENE, scene_id="20240601T070000_x", spacecraft="Sentinel-2C", sun_zenith_deg=60.0
    )
    gas = _plume(peak, direction=-np.pi / 4)
    column, signal = forward_signal(lut, scene.spacecraft, scene.amf)
    chip = replace(_day(1, signal=-np.log1p(np.interp(gas, column, signal))), scene=scene)
    if target is not None:
        chip = replace(chip, bands={**chip.bands, **target})
    chips = [chip]
    for i in range(1, 6):
        when = scene.time - timedelta(days=5 * i)
        past = replace(scene, scene_id=f"{when:%Y%m%dT%H%M%S}_x", time=when, sun_zenith_deg=30.0)
        chips.append(replace(_day(9 + i), scene=past))
    by_id = {c.scene.scene_id: c for c in chips}
    monkeypatch.setattr(detect_mod, "list_scenes", lambda *_a, **_k: [c.scene for c in chips])
    monkeypatch.setattr(detect_mod, "fetch_chip", lambda s, _bbox, **_k: by_id[s.scene_id])
    monkeypatch.setattr(
        detect_mod,
        "sample_wind_at",
        lambda _roi, when, **_k: WindSample.from_uv(when, 3.0, 3.0, ERA5_LAND_HOURLY_ID),
    )
    grid = _grid()
    where = (
        grid.x0 + (source[1] + 0.5) * grid.xscale,
        grid.y0 - (source[0] + 0.5) * grid.yscale,
    )
    box = BBox(west=54.0, south=38.45, east=54.06, north=38.5)
    result = analyze(box, scene.scene_id, source_lonlat=where, mc=McParams(n=50), **options)  # type: ignore[arg-type]
    return result, chips, gas


def test_the_rate_is_that_of_the_gas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every day is used, and the signal is read with the target's own sun and satellite."""
    result, (target, *days), gas = _analyze(monkeypatch)
    signal = clean_signal(target, days, _SOURCE)
    np.testing.assert_allclose(result.delta_r, np.expm1(-signal))
    # With the wind toward north and east, which a strong plume would pass the other way round too.
    assert result.source_score == pytest.approx(_test(signal, (3.0, 3.0)).score)
    expected = invert_fractional_signal(
        np.expm1(-signal), load_lut(), "Sentinel-2C", target.scene.amf
    )
    np.testing.assert_allclose(result.delta_omega, expected)
    mask = result.plume.mask
    mass, length = ime_kg(gas, mask, result.grid), plume_length_m(mask, result.grid)
    rate = u_eff_ms(float(np.hypot(3.0, 3.0))) * mass / length * 3600
    assert result.emission.q_kg_h == pytest.approx(rate, rel=0.15)
    # There is no second image whose columns could end at the edge of the table.
    assert result.clip_fractions["ref_hi"] == result.clip_fractions["ref_lo"] == 0.0
    assert not {f for f in result.flags if f.startswith("source_")}


@pytest.mark.parametrize("marked", [True, False])
def test_a_score_between_the_bars_needs_the_mark_of_the_mask_rule(
    monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    test, rule = detect_mod.find_source_plume, detect_mod.detect_plume

    def between(*args: Any) -> SourcePlume:
        return replace(test(*args), score=3.5)  # type: ignore[type-var]

    asked: list[np.ndarray] = []

    def marks(field: np.ndarray, **kwargs: Any) -> PlumeMask:
        asked.append(field)
        return replace(rule(field, **kwargs), source_hit=marked)

    monkeypatch.setattr(detect_mod, "find_source_plume", between)
    monkeypatch.setattr(detect_mod, "detect_plume", marks)
    result, *_ = _analyze(monkeypatch)
    assert (result.emission.q_kg_h > 0 and result.plume.source_hit is True) is marked
    # The rule is asked as it is used alone: on the frozen table, not on the one for the rates.
    assert len(asked) == 1
    if not marked:
        assert np.nanmax(np.abs(asked[0] - result.delta_omega)) > 1e-3


def test_the_users_threshold_and_smallest_area_reach_the_outline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[float, int]] = []
    draw = detect_mod.outline_source_plume

    def outline(*args: Any, k_sigma: float, min_area_px: int) -> PlumeMask:
        asked.append((k_sigma, min_area_px))
        return draw(*args, k_sigma=k_sigma, min_area_px=min_area_px)

    monkeypatch.setattr(detect_mod, "outline_source_plume", outline)
    _analyze(monkeypatch, k_sigma=2.75, min_area_px=9)
    assert asked == [(k, 9) for k in (2.75, 1.5, 1.75, 2.0, 2.25, 2.5)]


def test_a_mark_elsewhere_stays_with_its_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    result, *_ = _analyze(monkeypatch, peak=3.0, source=(40, 40))
    assert result.source_score is not None
    assert result.source_score < 3.0
    assert result.plume.n_pixels > 0
    assert "source_not_in_mask" in result.flags
    assert "source_mark_rejected" not in result.flags


def test_a_plume_that_cannot_be_outlined_is_said_to_be_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not "does not look like a plume": it does, and only its outline is missing."""
    result, *_ = _analyze(monkeypatch, peak=0.4, min_area_px=5000)
    assert result.source_score is not None
    assert result.source_score > 4.0
    assert "source_plume_not_outlined" in result.flags
    assert "source_mark_rejected" not in result.flags
    assert result.plume.n_pixels == 0
    assert np.isnan(result.emission.q_kg_h)


def test_without_data_around_the_source_the_mask_rule_stands_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows, cols = np.indices((_N, _N))
    hole = np.maximum(abs(rows - _SOURCE[0]), abs(cols - _SOURCE[1])) < 14
    empty = {b: np.where(hole, 0.0, v) for b, v in _day(1).bands.items()}
    result, *_ = _analyze(monkeypatch, target=empty)
    assert result.source_score is None
    assert "source_test_unavailable" in result.flags
