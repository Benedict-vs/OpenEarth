"""Stage 6 — detection orchestrator end-to-end (offline, fully faked EE)."""

from __future__ import annotations

import itertools
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from openearth.ee.pixels import GridSpec, grid_for
from openearth.errors import JobError, RetrievalError
from openearth.geometry import BBox
from openearth.methane import detect as detect_mod
from openearth.methane import retrieval as retrieval_mod
from openearth.methane.constants import SUPPORTED_SPACECRAFT
from openearth.methane.conversion import forward_signal, load_lut
from openearth.methane.detect import DetectionResult, analyze
from openearth.methane.ime import McParams, ime_kg, plume_length_m, u_eff_ms
from openearth.methane.plume import detect_plume
from openearth.methane.rate_range import source_rate_range
from openearth.methane.retrieval import CHIP_BANDS, RetrievalChip
from openearth.methane.scenes import S2Scene
from openearth.methane.wind import ERA5_LAND_HOURLY_ID, WindSample

_BBOX = BBox(53.95, 38.45, 53.99, 38.49)
_SHAPE = (60, 60)


def _grid() -> GridSpec:
    g = grid_for(_BBOX, 20)
    return GridSpec(
        x0=g.x0, y0=g.y0, xscale=g.xscale, yscale=g.yscale, width=_SHAPE[1], height=_SHAPE[0]
    )


def _target_scene() -> S2Scene:
    return S2Scene(
        "20180619T074619_x",
        datetime(2018, 6, 19, 7, 46, tzinfo=UTC),
        5.0,
        50,
        "Sentinel-2A",
        40.0,
        5.0,
    )


def _reference_scene() -> S2Scene:
    return S2Scene(
        "20180609T074619_x",
        datetime(2018, 6, 9, 7, 46, tzinfo=UTC),
        5.0,
        50,
        "Sentinel-2A",
        40.0,
        5.0,
    )


def _truth_delta_omega() -> np.ndarray:
    rows, cols = np.indices(_SHAPE)
    cr, cc = 30, 30
    return 0.4 * np.exp(-(((rows - cr) ** 2 + (cols - cc) ** 2) / (2 * 6.0**2)))


def _chip_from_delta_omega(scene: S2Scene, d_omega: np.ndarray) -> RetrievalChip:
    """Craft B11/B12 so mbsp+invert reproduces *d_omega* for *scene*.

    With R11 constant and R12 = R11·(1 + m(ΔΩ)), MBSP recovers ΔR ≈ m and the
    LUT inverts it back to ΔΩ.
    """
    lut = load_lut()
    do_grid, m_grid = forward_signal(lut, scene.spacecraft, scene.amf)
    m_field = np.interp(d_omega, do_grid, m_grid)
    r11 = np.full(_SHAPE, 0.2, dtype=np.float32)
    r12 = (r11 * (1.0 + m_field)).astype(np.float32)
    bands = {"B11": r11, "B12": r12}
    for extra in CHIP_BANDS[2:]:
        bands[extra] = np.full(_SHAPE, 0.15, dtype=np.float32)
    return RetrievalChip(scene=scene, grid=_grid(), bands=bands)


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_delta: np.ndarray,
    ref_delta: np.ndarray | None = None,
    target: S2Scene | None = None,
    reference: S2Scene | None = None,
) -> dict[str, int]:
    counts = {"fetch_chip": 0}
    target = target or _target_scene()
    reference = reference or _reference_scene()

    def fake_list_scenes(*_a: object, **_k: object) -> list[S2Scene]:
        return [target, reference]

    def fake_fetch_chip(scene: S2Scene, bbox: BBox, **_k: object) -> RetrievalChip:
        counts["fetch_chip"] += 1
        if scene.scene_id == target.scene_id:
            return _chip_from_delta_omega(scene, target_delta)
        delta = ref_delta if ref_delta is not None else np.zeros(_SHAPE)
        return _chip_from_delta_omega(scene, delta)

    def fake_wind(_roi: object, when: datetime, **_k: object) -> WindSample:
        return WindSample.from_uv(when, 4.0, 0.0, ERA5_LAND_HOURLY_ID)

    monkeypatch.setattr(detect_mod, "list_scenes", fake_list_scenes)
    monkeypatch.setattr(detect_mod, "fetch_chip", fake_fetch_chip)
    monkeypatch.setattr(detect_mod, "sample_wind_at", fake_wind)
    return counts


# ── golden path ──


def test_analyze_recovers_injected_plume_q_within_20pct(monkeypatch: pytest.MonkeyPatch) -> None:
    truth = _truth_delta_omega()
    _install_fakes(monkeypatch, target_delta=truth)

    result = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=300, seed=3))
    grid = _grid()
    pm = detect_plume(truth, grid, k_sigma=2.0)
    q_true = u_eff_ms(4.0) / plume_length_m(pm.mask, grid) * ime_kg(truth, pm.mask, grid) * 3600.0

    assert "no_plume" not in result.flags
    assert result.emission.q_kg_h == pytest.approx(q_true, rel=0.20)
    assert result.reference is not None
    assert result.method == "mbmp"
    assert np.isfinite(result.calibration["c_target"])
    assert np.isfinite(result.calibration["c_ref"])


def test_the_same_plume_gives_the_same_rate_from_every_spacecraft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each spacecraft sees the same gas with a different strength (2C 17 % weaker than 2A), so
    the rate agrees only if every pass is inverted with its own spacecraft's curve."""
    rates = {}
    for spacecraft in sorted(SUPPORTED_SPACECRAFT):
        target = replace(_target_scene(), spacecraft=spacecraft)
        reference = replace(_reference_scene(), spacecraft=spacecraft)
        _install_fakes(
            monkeypatch, target_delta=_truth_delta_omega(), target=target, reference=reference
        )
        result = analyze(_BBOX, target.scene_id, mc=McParams(n=50, seed=3))
        rates[spacecraft] = result.emission.q_kg_h
    assert set(rates) == {"Sentinel-2A", "Sentinel-2B", "Sentinel-2C"}
    for rate in rates.values():
        assert rate == pytest.approx(rates["Sentinel-2A"], rel=0.01)


@pytest.mark.parametrize(
    ("target_craft", "reference_craft"),
    [("Sentinel-2C", "Sentinel-2A"), ("Sentinel-2A", "Sentinel-2C")],
)
def test_a_reference_of_another_spacecraft_is_read_with_its_own_curve(
    monkeypatch: pytest.MonkeyPatch, target_craft: str, reference_craft: str
) -> None:
    """Both days hold the same extra column, so nothing is left after subtracting. Read with the
    target's curve, the other day would leave a sixth of it behind."""
    everywhere = np.full(_SHAPE, 0.3)
    _install_fakes(
        monkeypatch,
        target_delta=everywhere,
        ref_delta=everywhere,
        target=replace(_target_scene(), spacecraft=target_craft),
        reference=replace(_reference_scene(), spacecraft=reference_craft),
    )
    monkeypatch.setattr(retrieval_mod, "_fit_c", lambda *_a, **_k: 1.0)  # keep the offset
    result = analyze(
        _BBOX,
        _target_scene().scene_id,
        reference_scene_id=_reference_scene().scene_id,
        mc=McParams(n=50, seed=3),
    )
    np.testing.assert_allclose(result.delta_omega, 0.0, atol=1e-3)


def _textured_chip(
    scene: S2Scene,
    base11: np.ndarray,
    base12: np.ndarray,
    *,
    flare_rc: tuple[int, int, int, int] | None = None,
) -> RetrievalChip:
    """A textured plume-free chip (robust_sigma > 0), optionally with a SWIR flare."""
    b11, b12 = base11.copy(), base12.copy()
    if flare_rc is not None:
        r0, r1, c0, c1 = flare_rc
        b11[r0:r1, c0:c1] = 0.1  # low B11, bright B12 → ρ12/ρ11 = 9 ≫ 2.88 (SWIR hot)
        b12[r0:r1, c0:c1] = 0.9
    bands: dict[str, np.ndarray] = {"B11": b11, "B12": b12}
    for extra in CHIP_BANDS[2:]:
        bands[extra] = np.full(_SHAPE, 0.15, dtype=np.float32)
    return RetrievalChip(scene=scene, grid=_grid(), bands=bands)


def test_mbmp_flare_state_transition_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    from openearth.methane.conversion import invert_fractional_signal, load_mask_lut
    from openearth.methane.retrieval import mbsp

    # A shared textured background so both chips difference to ~0 off the flare (and
    # robust_sigma > 0, as on real chips). A 4×4 lit flare is in the reference only.
    rng = np.random.default_rng(0)
    base11 = rng.uniform(0.18, 0.24, _SHAPE).astype(np.float32)
    base12 = (base11 * (1.0 + rng.normal(0.0, 0.008, _SHAPE))).astype(np.float32)
    flare = (10, 14, 10, 14)
    target, reference = _target_scene(), _reference_scene()

    def fake_list_scenes(*_a: object, **_k: object) -> list[S2Scene]:
        return [target, reference]

    def fake_fetch_chip(scene: S2Scene, bbox: BBox, **_k: object) -> RetrievalChip:
        if scene.scene_id == target.scene_id:
            return _textured_chip(scene, base11, base12)
        return _textured_chip(scene, base11, base12, flare_rc=flare)

    def fake_wind(_roi: object, when: datetime, **_k: object) -> WindSample:
        return WindSample.from_uv(when, 4.0, 0.0, ERA5_LAND_HOURLY_ID)

    monkeypatch.setattr(detect_mod, "list_scenes", fake_list_scenes)
    monkeypatch.setattr(detect_mod, "fetch_chip", fake_fetch_chip)
    monkeypatch.setattr(detect_mod, "sample_wind_at", fake_wind)

    # Old path (no NHI): the reference flare inverts to a large ΔΩ, so plain MBMP
    # differencing invents a positive plume component at the flare cluster.
    mlut = load_mask_lut()
    tgt = _textured_chip(target, base11, base12)
    ref = _textured_chip(reference, base11, base12, flare_rc=flare)
    dot = invert_fractional_signal(
        mbsp(tgt.bands["B11"].astype(np.float64), tgt.bands["B12"].astype(np.float64)).delta_r,
        mlut,
        "Sentinel-2A",
        target.amf,
    )
    dor = invert_fractional_signal(
        mbsp(ref.bands["B11"].astype(np.float64), ref.bands["B12"].astype(np.float64)).delta_r,
        mlut,
        "Sentinel-2A",
        reference.amf,
    )
    fake = detect_plume(dot - dor, _grid(), k_sigma=2.0)
    assert fake.mask[10:14, 10:14].any(), "old path should invent a plume at the flare"

    # New path (analyze opts into NHI): the flare is counted and excluded, no plume.
    result = analyze(_BBOX, target.scene_id, method="mbmp", mc=McParams(n=50, seed=0))
    assert result.n_hot_reference == 16  # the 4×4 cluster (post-floor, pre-dilation)
    assert result.n_hot_target == 0
    assert not result.plume.mask[10:14, 10:14].any()
    assert result.flare_distance_m is None  # no source to measure from

    # With a source its distance is recorded. It is a fact and raises no flag (methods §8.8).
    for rc in ((12, 20), (12, 45)):
        result = analyze(
            _BBOX, target.scene_id, source_lonlat=_lonlat_of(*rc), mc=McParams(n=50, seed=0)
        )
        # The nearest hot pixel is in column 13, and a pixel is 20 m wide.
        assert result.flare_distance_m == pytest.approx((rc[1] - 13) * 20, rel=0.05)
        assert not [f for f in result.flags if "flare" in f]


def test_progress_called_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    steps: list[tuple[int, int, str]] = []
    analyze(
        _BBOX,
        "20180619T074619_x",
        mc=McParams(n=50),
        on_progress=lambda i, n, label: steps.append((i, n, label)),
    )
    assert [s[0] for s in steps] == [1, 2, 3, 4, 5, 6, 7]
    assert all(s[1] == 7 for s in steps)


def test_cancel_between_steps_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    cancel = threading.Event()

    def on_progress(i: int, _n: int, _label: str) -> None:
        if i == 3:
            cancel.set()  # trip the cancel before step 4's check

    with pytest.raises(JobError, match="cancelled"):
        analyze(
            _BBOX, "20180619T074619_x", mc=McParams(n=50), on_progress=on_progress, cancel=cancel
        )


def test_no_plume_is_valid_result(monkeypatch: pytest.MonkeyPatch) -> None:
    # Flat ΔΩ ⇒ no plume; a valid result with NaN emission, not an exception.
    _install_fakes(monkeypatch, target_delta=np.zeros(_SHAPE))
    result = analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50))
    assert "no_plume" in result.flags
    assert np.isnan(result.emission.q_kg_h)
    assert result.plume.n_pixels == 0


_V2_SNAPSHOT = Path(__file__).parent / "data" / "ch4_lut_v2_snapshot.npz"


def test_footprint_invariant_under_lut_swap(monkeypatch: pytest.MonkeyPatch) -> None:
    # Stage 2: the plume mask is thresholded on the ΔΩ from the FROZEN mask LUT, so swapping the
    # *reporting* LUT must leave the mask BIT-IDENTICAL while the reported ΔΩ (and therefore
    # IME/Q) change — the footprint is invariant to a reporting-LUT recalibration by construction.
    truth = _truth_delta_omega()  # crafts R11/R12 via the packaged v3 LUT → ΔR is fixed
    _install_fakes(monkeypatch, target_delta=truth, ref_delta=np.zeros(_SHAPE))
    v3 = load_lut()
    v2 = load_lut(_V2_SNAPSHOT)
    assert v3.version != v2.version

    # Only the reporting `load_lut` is swapped; `load_mask_lut` (the frozen mask inversion) is not.
    monkeypatch.setattr(detect_mod, "load_lut", lambda *_a, **_k: v3)
    r3 = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=80, seed=1))
    monkeypatch.setattr(detect_mod, "load_lut", lambda *_a, **_k: v2)
    r2 = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=80, seed=1))

    # The point of the stage: identical footprint under any reporting-LUT substitution.
    assert r3.plume.n_pixels > 0
    assert np.array_equal(r3.plume.mask, r2.plume.mask)
    # And the swap genuinely changed the reported columns (else the test proves nothing).
    assert not np.allclose(r3.delta_omega, r2.delta_omega, equal_nan=True)
    assert r3.emission.ime_kg != r2.emission.ime_kg


def test_two_sigmas_are_distinct(monkeypatch: pytest.MonkeyPatch) -> None:
    # After Stage 2 there are two σ's in different units: the mask threshold σ (ΔR space,
    # on PlumeMask) and the retrieval-noise σ (ΔΩ, on the estimate). They must not coincide.
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    result = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=80, seed=1))
    assert np.isfinite(result.plume.sigma)  # ΔR-space mask σ
    assert np.isfinite(result.emission.sigma_noise_delta_omega)  # ΔΩ-space noise σ
    assert result.plume.sigma != result.emission.sigma_noise_delta_omega


# ── Stage 2 diagnostics (fixes 2, 3, 4) ──


def test_clip_fractions_present_and_clipped_inversion_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The information-free clipped_inversion flag is replaced by per-pass in-mask
    edge fractions (fix 3)."""
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega(), ref_delta=np.zeros(_SHAPE))
    result = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=60, seed=1))
    assert "clipped_inversion" not in result.flags  # dead flag
    assert set(result.clip_fractions) == {"target_lo", "target_hi", "ref_lo", "ref_hi"}
    assert all(0.0 <= v <= 1.0 for v in result.clip_fractions.values())


def test_mask_stability_diagnostic_populated(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MC k-sweep pixel counts are surfaced for the details table (fix 4c)."""
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    result = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=60, seed=1))
    by_k = result.emission.mask_npx_by_k
    assert by_k
    assert len(by_k) == len(McParams().k_grid)
    assert all(isinstance(v, int) for v in by_k.values())


def _blob_at(row: int, col: int, amplitude: float = 0.4) -> np.ndarray:
    # Noise keeps the MAD-based σ finite: on a noiseless field a small blob gives
    # σ ≈ 0, nothing is detected, and a "not flagged" assertion passes vacuously.
    rows, cols = np.indices(_SHAPE)
    noise = np.random.default_rng(row * 100 + col).normal(0.0, 0.01, _SHAPE)
    return noise + amplitude * np.exp(-(((rows - row) ** 2 + (cols - col) ** 2) / (2 * 3.0**2)))


@pytest.mark.parametrize("with_source", [True, False])
@pytest.mark.parametrize(
    ("ref_delta", "expected"),
    [
        (_blob_at(8, 50), False),  # a residual ~600 m away says nothing about this source
        (_blob_at(30, 30, amplitude=0.15), True),  # a weaker plume at the same source
    ],
)
def test_reference_contamination_needs_enhancement_at_the_plume(
    monkeypatch: pytest.MonkeyPatch, ref_delta: np.ndarray, expected: bool, with_source: bool
) -> None:
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega(), ref_delta=ref_delta)
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        source_lonlat=_lonlat_of(30, 30) if with_source else None,
        mc=McParams(n=50, seed=1),
    )
    assert result.plume.n_pixels > 0
    # At a given source it came up as often without a plume on the reference day (methods §8.8).
    assert ("possible_reference_contamination" in result.flags) is (expected and not with_source)


@pytest.mark.parametrize("source_rc", [None, (30, 30)])
def test_a_blob_in_the_reference_alone_is_not_a_mark_that_looks_like_ground(
    monkeypatch: pytest.MonkeyPatch, source_rc: tuple[int, int] | None
) -> None:
    """Nine in ten real runs without a source and without a mark carried the flag: there is
    no spot that could stand out on both days (methods §8.8)."""
    empty = _blob_at(30, 30, amplitude=0.0)
    _install_fakes(monkeypatch, target_delta=empty, ref_delta=_blob_at(8, 50))
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        reference_mode="single",
        source_lonlat=_lonlat_of(*source_rc) if source_rc else None,
        mc=McParams(n=50, seed=1),
    )
    # These 60 pixels are too few for the source test, which the mask rule then replaces.
    assert result.flags == ["source_test_unavailable"] * bool(source_rc) + ["no_plume"]


@pytest.mark.parametrize(("darker", "flagged"), [(1.0, False), (0.5, True)])
def test_a_signal_beyond_the_conversion_table_is_flagged(
    monkeypatch: pytest.MonkeyPatch, darker: float, flagged: bool
) -> None:
    """*darker*: B12 under the mark, against a plume of 3 mol/m². Halved, no methane does that."""
    plume = _blob_at(30, 30, amplitude=3.0)
    _install_fakes(monkeypatch, target_delta=plume)
    chip = _chip_from_delta_omega(_target_scene(), plume)
    chip.bands["B12"][plume > 1.0] *= darker
    fetch = detect_mod.fetch_chip
    monkeypatch.setattr(
        detect_mod,
        "fetch_chip",
        lambda scene, bbox: chip if scene.scene_id == chip.scene.scene_id else fetch(scene, bbox),
    )
    result = analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50, seed=1))
    assert result.plume.n_pixels > 0
    assert ("lut_hi_clipped_mask" in result.flags) is flagged


def test_flare_distance_is_the_one_of_the_nearer_flare(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(0)
    base11 = rng.uniform(0.18, 0.24, _SHAPE).astype(np.float32)
    base12 = (base11 * (1.0 + rng.normal(0.0, 0.008, _SHAPE))).astype(np.float32)
    # Columns of the flare's right edge: 13 in one image, 33 in the other; the source is at 45.
    flares = {13: (10, 14, 10, 14), 33: (10, 14, 30, 34)}
    target, reference = _target_scene(), _reference_scene()
    for on_target, on_reference in ((13, 33), (33, 13)):
        _install_fakes(monkeypatch, target_delta=np.zeros(_SHAPE))
        chips = {
            target.scene_id: _textured_chip(target, base11, base12, flare_rc=flares[on_target]),
            reference.scene_id: _textured_chip(
                reference, base11, base12, flare_rc=flares[on_reference]
            ),
        }
        monkeypatch.setattr(
            detect_mod, "fetch_chip", lambda scene, _bbox, _c=chips, **_k: _c[scene.scene_id]
        )
        result = analyze(
            _BBOX,
            target.scene_id,
            source_lonlat=_lonlat_of(12, 45),
            reference_mode="single",
            mc=McParams(n=50, seed=0),
        )
        assert result.flare_distance_m == pytest.approx((45 - 33) * 20, rel=0.05)


def test_reference_from_another_tile_or_orbit_is_no_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It adds 2 to 6 % noise, not enough to doubt a result (methods §8.8)."""
    target = S2Scene(
        "20180619T074619_20180619T075534_T39RUN",
        datetime(2018, 6, 19, 7, 46, tzinfo=UTC),
        5.0,
        50,
        "Sentinel-2A",
        40.0,
        5.0,
    )
    reference = S2Scene(
        "20180609T074619_20180609T075534_T40RUN",  # different MGRS tile
        datetime(2018, 6, 9, 7, 46, tzinfo=UTC),
        5.0,
        7,  # and orbit
        "Sentinel-2A",
        40.0,
        5.0,
    )
    _install_fakes(
        monkeypatch,
        target_delta=_truth_delta_omega(),
        ref_delta=np.zeros(_SHAPE),
        target=target,
        reference=reference,
    )
    result = analyze(
        _BBOX, target.scene_id, method="mbmp", reference_mode="single", mc=McParams(n=50, seed=1)
    )
    assert result.reference is not None
    assert result.flags == []


@pytest.mark.parametrize("role", ["target", "reference"])
def test_unsupported_spacecraft_is_refused_before_its_chip_is_fetched(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    scenes = {"target": _target_scene(), "reference": _reference_scene()}
    scenes[role] = replace(scenes[role], spacecraft="Sentinel-2D")
    counts = _install_fakes(monkeypatch, target_delta=np.zeros(_SHAPE), **scenes)
    with pytest.raises(RetrievalError, match=r"Sentinel-2D, which .* does not support"):
        analyze(_BBOX, scenes["target"].scene_id, reference_scene_id=scenes["reference"].scene_id)
    assert counts["fetch_chip"] == (0 if role == "target" else 1)  # the target's own chip


@pytest.mark.parametrize("role", ["target", "reference"])
def test_a_table_without_2c_refuses_2c_before_its_chip_is_fetched(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """OPENEARTH_LUT_PATH can name an older table; it used to fail only after every download."""
    scenes = {"target": _target_scene(), "reference": _reference_scene()}
    scenes[role] = replace(scenes[role], spacecraft="Sentinel-2C")
    counts = _install_fakes(monkeypatch, target_delta=np.zeros(_SHAPE), **scenes)
    full = load_lut()
    old = replace(full, version="5", m={k: v for k, v in full.m.items() if k != "Sentinel-2C"})
    monkeypatch.setattr(detect_mod, "load_lut", lambda *_a: old)
    with pytest.raises(RetrievalError, match=r"version 5\) has no curve for Sentinel-2C"):
        analyze(_BBOX, scenes["target"].scene_id, reference_scene_id=scenes["reference"].scene_id)
    assert counts["fetch_chip"] == (0 if role == "target" else 1)  # the target's own chip


def test_mbsp_skips_reference_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    steps: list[tuple[int, int, str]] = []
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbsp",
        mc=McParams(n=50),
        on_progress=lambda i, n, label: steps.append((i, n, label)),
    )
    assert counts["fetch_chip"] == 1  # target only
    assert result.reference is None
    assert steps[2] == (3, 7, "skipped")
    assert [s[0] for s in steps] == [1, 2, 3, 4, 5, 6, 7]


def test_mbmp_without_usable_reference_is_recorded_as_mbsp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only candidate is 80 % cloud → pick_reference() is None. The run used to be
    # stored as "mbmp" with no flag while computing target-only ΔΩ (= MBSP).
    cloudy = S2Scene(
        "20180609T074619_x",
        datetime(2018, 6, 9, 7, 46, tzinfo=UTC),
        80.0,
        50,
        "Sentinel-2A",
        40.0,
        5.0,
    )
    counts = _install_fakes(monkeypatch, target_delta=_truth_delta_omega(), reference=cloudy)
    result = analyze(_BBOX, "20180619T074619_x", method="mbmp", mc=McParams(n=50))
    assert result.method == "mbsp"
    assert "no_reference_mbsp_fallback" in result.flags
    assert result.reference is None
    assert counts["fetch_chip"] == 1  # target only


def _lonlat_of(row: int, col: int) -> tuple[float, float]:
    g = _grid()
    return (g.x0 + (col + 0.5) * g.xscale, g.y0 - (row + 0.5) * g.yscale)


def test_source_flags_when_the_plume_is_not_at_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Plume at (30, 30); a source on empty ground at (5, 5) used to be silently
    # replaced by the peak blob. Korpezhe (2026-11): a residual 1.4 km away.
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega())
    at = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbmp",
        source_lonlat=_lonlat_of(30, 30),
        mc=McParams(n=50),
    )
    off = analyze(
        _BBOX, "20180619T074619_x", method="mbmp", source_lonlat=_lonlat_of(5, 5), mc=McParams(n=50)
    )
    outside = analyze(
        _BBOX, "20180619T074619_x", method="mbmp", source_lonlat=(0.0, 0.0), mc=McParams(n=50)
    )
    assert "source_not_in_mask" not in at.flags
    assert "source_not_in_mask" in off.flags
    assert "source_outside_chip" in outside.flags
    # The distance quantifies the miss: ~0 at the source, hundreds of m off it.
    assert at.source_distance_m is not None
    assert at.source_distance_m < 50
    assert off.source_distance_m is not None
    assert off.source_distance_m > 200


# ── Composite reference (the default) ──


def _member(scene_id: str, day: int, *, sun_zenith: float = 40.0) -> S2Scene:
    """A same-orbit, same-spacecraft reference-set candidate."""
    return S2Scene(
        scene_id,
        datetime(2018, 6, day, 7, 46, tzinfo=UTC),
        5.0,
        50,
        "Sentinel-2A",
        sun_zenith,
        5.0,
    )


def _install_composite_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_delta: np.ndarray,
    members: list[S2Scene],
    member_delta: np.ndarray | None = None,
) -> dict[str, int]:
    target = _target_scene()
    counts = {"fetch_chip": 0}

    def fake_list_scenes(*_a: object, **_k: object) -> list[S2Scene]:
        return [target, *members]

    def fake_fetch_chip(scene: S2Scene, bbox: BBox, **_k: object) -> RetrievalChip:
        counts["fetch_chip"] += 1
        if scene.scene_id == target.scene_id:
            return _chip_from_delta_omega(scene, target_delta)
        delta = member_delta if member_delta is not None else np.zeros(_SHAPE)
        return _chip_from_delta_omega(scene, delta)

    def fake_wind(_roi: object, when: datetime, **_k: object) -> WindSample:
        return WindSample.from_uv(when, 4.0, 0.0, ERA5_LAND_HOURLY_ID)

    monkeypatch.setattr(detect_mod, "list_scenes", fake_list_scenes)
    monkeypatch.setattr(detect_mod, "fetch_chip", fake_fetch_chip)
    monkeypatch.setattr(detect_mod, "sample_wind_at", fake_wind)
    return counts


def test_composite_is_the_automatic_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    members = [_member(f"2018060{d}T074619_x", d) for d in (9, 6, 4, 2)]
    _install_composite_fakes(monkeypatch, target_delta=_truth_delta_omega(), members=members)
    result = analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50, seed=1))
    assert result.reference_mode == "composite"
    assert len(result.reference_members) == 4


def test_composite_reference_medians_members(monkeypatch: pytest.MonkeyPatch) -> None:
    members = [_member(f"20180{d:02d}09T074619_x", d) for d in (6, 4, 2)] + [
        _member("20180531T074619_x", 1),
        _member("20180528T074619_x", 1),
    ]
    counts = _install_composite_fakes(
        monkeypatch, target_delta=_truth_delta_omega(), members=members
    )
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbmp",
        reference_mode="composite",
        mc=McParams(n=60, seed=1),
    )
    assert result.reference_mode == "composite"
    assert len(result.reference_members) == detect_mod.COMPOSITE_SIZE  # 5 medianed
    assert counts["fetch_chip"] == 1 + detect_mod.COMPOSITE_SIZE  # target + k members
    assert "composite_reference_unavailable" not in result.flags
    # The composite reference is the nearest member (display anchor).
    assert result.reference is not None
    assert result.reference.scene_id == result.reference_members[0].scene_id


def test_composite_falls_back_to_single_when_too_few(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only 2 eligible members (< COMPOSITE_MIN) → graceful single fallback.
    members = [_member("20180609T074619_x", 9), _member("20180604T074619_x", 4)]
    counts = _install_composite_fakes(
        monkeypatch, target_delta=_truth_delta_omega(), members=members
    )
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbmp",
        reference_mode="composite",
        mc=McParams(n=50, seed=1),
    )
    assert "composite_reference_unavailable" in result.flags
    assert result.reference_mode == "single"
    assert result.reference_members == []
    assert counts["fetch_chip"] == 2  # target + one single reference


def test_composite_amf_spread_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    # Members whose solar zenith spans a wide range → AMF max−min > AMF_SPREAD_MAX.
    members = [
        _member("20180609T074619_x", 9, sun_zenith=30.0),
        _member("20180604T074619_x", 4, sun_zenith=40.0),
        _member("20180530T074619_x", 1, sun_zenith=55.0),
    ]
    _install_composite_fakes(monkeypatch, target_delta=_truth_delta_omega(), members=members)
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbmp",
        reference_mode="composite",
        mc=McParams(n=50, seed=1),
    )
    assert "composite_amf_spread" in result.flags
    assert result.composite_amf_spread > detect_mod.AMF_SPREAD_MAX


def test_composite_is_inverted_at_the_median_air_mass_factor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    members = [_member(f"R{z}", d, sun_zenith=float(z)) for d, z in ((9, 60), (4, 30), (2, 45))]
    _install_composite_fakes(monkeypatch, target_delta=_truth_delta_omega(), members=members)
    amfs: list[float] = []
    retrieve = detect_mod._retrieve_pass

    def spy(chip: RetrievalChip, amf: float, *luts: Any) -> Any:
        amfs.append(amf)
        return retrieve(chip, amf, *luts)

    monkeypatch.setattr(detect_mod, "_retrieve_pass", spy)
    analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50))
    assert amfs == [_target_scene().amf, members[2].amf]  # target, then the 45° member's


def test_a_run_can_be_cancelled_between_reference_downloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    members = [_member(f"R{d}", d) for d in (9, 7, 5, 3, 1)]
    counts = _install_composite_fakes(
        monkeypatch, target_delta=_truth_delta_omega(), members=members
    )
    cancel = threading.Event()
    labels: list[str] = []

    def on_progress(step: int, _total: int, label: str) -> None:
        labels.append(label)
        if label == "Fetching reference 2 of 5":
            cancel.set()

    with pytest.raises(JobError, match="cancelled"):
        analyze(
            _BBOX,
            "20180619T074619_x",
            mc=McParams(n=50),
            on_progress=on_progress,
            cancel=cancel,
        )
    assert labels[-2:] == ["Fetching reference 1 of 5", "Fetching reference 2 of 5"]
    assert counts["fetch_chip"] == 3  # the target and two references, not all five


def test_explicit_reference_scene_id_ignores_composite(monkeypatch: pytest.MonkeyPatch) -> None:
    members = [_member(f"2018060{d}T074619_x", d) for d in (9, 4, 2)]
    _install_composite_fakes(monkeypatch, target_delta=_truth_delta_omega(), members=members)
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        method="mbmp",
        reference_scene_id="20180609T074619_x",  # explicit ⇒ single, composite ignored
        reference_mode="composite",
        mc=McParams(n=50, seed=1),
    )
    assert result.reference_mode == "single"
    assert result.reference_members == []
    assert result.reference is not None
    assert result.reference.scene_id == "20180609T074619_x"


def test_median_composite_chip_nan_behaviour() -> None:
    from openearth.methane.detect import _median_composite_chip

    grid = _grid()

    def chip(val: float, nan_at: tuple[int, int] | None = None) -> RetrievalChip:
        bands = {b: np.full(_SHAPE, val, dtype=np.float32) for b in CHIP_BANDS}
        if nan_at is not None:
            for b in CHIP_BANDS:
                bands[b][nan_at] = np.nan
        return RetrievalChip(scene=_member("m", 9), grid=grid, bands=bands)

    # Three members; one pixel NaN in a single member medians over the other two.
    composite = _median_composite_chip([chip(1.0, nan_at=(0, 0)), chip(2.0), chip(3.0)])
    assert composite.bands["B11"][0, 0] == pytest.approx(2.5)  # median(2, 3)
    assert composite.bands["B11"][5, 5] == pytest.approx(2.0)  # median(1, 2, 3)
    # A pixel NaN in every member stays NaN.
    all_nan = _median_composite_chip([chip(1.0, (1, 1)), chip(2.0, (1, 1)), chip(3.0, (1, 1))])
    assert np.isnan(all_nan.bands["B11"][1, 1])


def test_median_composite_keeps_the_band_ratio() -> None:
    """Brightness that changes from day to day must not leak into B12/B11: with a median per
    band, B11 came from one day and B12 from another."""
    from openearth.methane.detect import _median_composite_chip

    rng = np.random.default_rng(3)
    surface_ratio = 0.8 + 0.1 * rng.random(_SHAPE)  # the same ground on every day

    def chip(day_factor: float) -> RetrievalChip:
        b11 = rng.uniform(0.2, 0.6, _SHAPE)
        bands = {b: b11.astype(np.float32) for b in CHIP_BANDS}
        # Real days also differ in the ratio, by a factor and a little noise.
        noise = rng.normal(1.0, 0.01, _SHAPE)
        bands["B12"] = (b11 * surface_ratio * day_factor * noise).astype(np.float32)
        return RetrievalChip(scene=_member("m", 9), grid=_grid(), bands=bands)

    composite = _median_composite_chip([chip(f) for f in (0.95, 1.0, 1.02, 1.05, 0.98)])
    found = composite.bands["B12"] / composite.bands["B11"] / surface_ratio
    assert np.median(found) == pytest.approx(1.0, abs=0.01)
    assert np.std(found) < 0.01  # below one day's own noise


@pytest.mark.parametrize(("n_members", "n_partial"), [(3, 1), (5, 2), (4, 2), (5, 3)])
def test_median_composite_has_no_step_where_members_end(n_members: int, n_partial: int) -> None:
    """Members that cover only half the chip: their level must come from the ground all of them
    see, and their empty half (0, not NaN) must not enter the median."""
    from openearth.methane.detect import _median_composite_chip

    half = _SHAPE[1] // 2
    surface_ratio = np.full(_SHAPE, 0.8)
    surface_ratio[:, half:] = 0.88  # different ground in the two halves

    def chip(partial: bool) -> RetrievalChip:
        bands = {b: np.full(_SHAPE, 0.4, dtype=np.float32) for b in CHIP_BANDS}
        bands["B12"] = (0.4 * surface_ratio).astype(np.float32)
        if partial:
            for b in CHIP_BANDS:
                bands[b][:, :half] = 0.0
        return RetrievalChip(scene=_member("m", 9), grid=_grid(), bands=bands)

    composite = _median_composite_chip([chip(i < n_partial) for i in range(n_members)])
    assert composite.bands["B11"] == pytest.approx(0.4)
    assert composite.bands["B12"] / composite.bands["B11"] == pytest.approx(surface_ratio)


def test_source_pixel_is_the_one_containing_the_point() -> None:
    grid = _grid()
    for dx, dy in [(0.01, 0.01), (0.5, 0.5), (0.99, 0.99)]:
        lon, lat = grid.x0 + (15 + dx) * grid.xscale, grid.y0 - (40 + dy) * grid.yscale
        assert detect_mod._resolve_source_rc((lon, lat), grid) == (40, 15)
    # Just outside the north-west corner is outside, not pixel (0, 0).
    outside = (grid.x0 - 0.3 * grid.xscale, grid.y0 + 0.3 * grid.yscale)
    assert detect_mod._resolve_source_rc(outside, grid) is None


def _necked_delta(neck_amplitude: float = 0.4) -> np.ndarray:
    """A plume body around (30, 30) reaching a source at (30, 12) only by a 1-px neck."""
    field = np.random.default_rng(11).normal(0.0, 0.01, _SHAPE)
    field[27:34, 27:34] = 0.4
    field[30, 12:27] = neck_amplitude
    return field


def test_linked_mask_counts_as_at_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fakes(monkeypatch, target_delta=_necked_delta())
    result = analyze(
        _BBOX,
        "20180619T074619_x",
        source_lonlat=_lonlat_of(30, 12),
        reference_mode="single",
        mc=McParams(n=50, seed=1),
    )
    assert result.plume.source_linked
    # No warning: as often right as a direct hit (methods §8.8).
    assert result.flags == ["source_test_unavailable"]
    assert result.source_distance_m is not None
    assert result.source_distance_m > 200


def test_linked_enhancement_in_the_reference_is_not_contamination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fakes(monkeypatch, target_delta=_blob_at(30, 12), ref_delta=_necked_delta())
    result = analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50, seed=1))
    assert "possible_reference_contamination" not in result.flags


@pytest.mark.parametrize("sooty", [True, False])
def test_surface_change_flag(monkeypatch: pytest.MonkeyPatch, sooty: bool) -> None:
    _install_fakes(monkeypatch, target_delta=_blob_at(30, 30))
    fetch = detect_mod.fetch_chip

    def fetch_with_soot(scene: S2Scene, bbox: BBox, **kwargs: object) -> RetrievalChip:
        chip = fetch(scene, bbox, **kwargs)  # type: ignore[arg-type]
        if sooty and scene.scene_id == "20180619T074619_x":
            chip.bands["B8A"][15:46, 15:46] *= 0.7
        return chip

    monkeypatch.setattr(detect_mod, "fetch_chip", fetch_with_soot)
    mbmp = analyze(_BBOX, "20180619T074619_x", mc=McParams(n=50, seed=1))
    assert ("surface_change" in mbmp.flags) is sooty
    assert mbmp.surface_change is not None
    # Single-scene MBSP has no reference to compare with: unknown, not "unchanged".
    mbsp_run = analyze(_BBOX, "20180619T074619_x", method="mbsp", mc=McParams(n=50, seed=1))
    assert mbsp_run.surface_change is None
    assert "surface_change" not in mbsp_run.flags


# ── reference check: automatic runs pass over unusable scenes ──


def _install_reference_series(
    monkeypatch: pytest.MonkeyPatch,
    spoil: dict[str, str | tuple[slice, slice]],
    n_candidates: int = 7,
    refs: list[S2Scene] | None = None,
) -> tuple[list[S2Scene], list[str]]:
    """References 2, 4, … days before the target, or *refs*. *spoil* maps scene_id → clouded
    share or clouded pixels, or "half": no data in the eastern half."""
    target = _target_scene()
    if refs is None:
        refs = [_member(f"R{i}", 19 - 2 * i) for i in range(1, n_candidates + 1)]
    fetched: list[str] = []

    def fake_fetch_chip(scene: S2Scene, bbox: BBox, **_k: object) -> RetrievalChip:
        fetched.append(scene.scene_id)
        if scene.scene_id == target.scene_id:
            return _chip_from_delta_omega(scene, _truth_delta_omega())
        chip = _chip_from_delta_omega(scene, np.zeros(_SHAPE))
        defect = spoil.get(scene.scene_id)
        if defect == "half":
            for band in chip.bands.values():
                band[:, _SHAPE[1] // 2 :] = 0.0
        elif isinstance(defect, tuple):
            chip.bands["B2"][defect] += 0.3
        elif defect is not None:
            rows = int(_SHAPE[0] * float(defect))
            chip.bands["B2"][:rows] += 0.3
        return chip

    monkeypatch.setattr(detect_mod, "list_scenes", lambda *_a, **_k: [target, *refs])
    monkeypatch.setattr(detect_mod, "fetch_chip", fake_fetch_chip)
    monkeypatch.setattr(
        detect_mod,
        "sample_wind_at",
        lambda _roi, when, **_k: WindSample.from_uv(when, 4.0, 0.0, ERA5_LAND_HOURLY_ID),
    )
    return refs, fetched


def test_automatic_reference_passes_over_cloudy_and_incomplete_scenes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _refs, fetched = _install_reference_series(monkeypatch, {"R1": "0.5", "R2": "half"})
    result = analyze(_BBOX, _target_scene().scene_id, reference_mode="single", mc=McParams(n=50))
    assert result.reference is not None
    assert result.reference.scene_id == "R3"
    assert [s.scene_id for s in result.skipped_references] == ["R1", "R2"]
    assert fetched[1:] == ["R1", "R2", "R3"]  # stops at the first usable one
    assert result.reference_quality is not None
    assert result.reference_quality.usable
    assert not {"incomplete_reference", "reference_mismatch"} & set(result.flags)
    assert result.plume.n_pixels > 0


@pytest.mark.parametrize(
    ("spoil", "left_out", "used"),
    [
        ({}, [], ["R1", "R2", "R3", "R4", "R5"]),
        ({"R1": "0.5", "R4": "half"}, ["R1", "R4"], ["R2", "R3", "R5"]),
    ],
)
def test_a_composite_leaves_out_days_that_fail_the_pixel_check(
    monkeypatch: pytest.MonkeyPatch, spoil: dict[str, str], left_out: list[str], used: list[str]
) -> None:
    _install_reference_series(monkeypatch, spoil)
    result = analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=50))
    assert result.reference_mode == "composite"
    assert [m.scene_id for m in result.reference_members] == used
    assert [s.scene_id for s in result.skipped_references] == left_out
    assert result.reference is not None
    assert result.reference.scene_id == used[0]  # the nearest day that is in the median
    assert not {"incomplete_reference", "reference_mismatch"} & set(result.flags)


def test_the_days_left_out_change_nothing_in_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither their pixels nor their sun angle: as if they had not been in the archive."""
    days = [_member(f"R{i}", 19 - 2 * i, sun_zenith=38.0 + i) for i in (2, 3, 5)]
    bad = [_member("R1", 17, sun_zenith=60.0), _member("R4", 11, sun_zenith=65.0)]
    results = []
    for refs in ([*days, *bad], days):
        _install_reference_series(monkeypatch, {"R1": "0.5", "R4": "half"}, refs=refs)
        fetch = detect_mod.fetch_chip

        def fetch_with_noise(
            scene: S2Scene, bbox: BBox, fetch: Callable[..., RetrievalChip] = fetch
        ) -> RetrievalChip:
            chip = fetch(scene, bbox)
            rng = np.random.default_rng(sum(scene.scene_id.encode()))
            chip.bands["B12"] *= 1.0 + rng.normal(0.0, 0.003, _SHAPE).astype(np.float32)
            return chip

        monkeypatch.setattr(detect_mod, "fetch_chip", fetch_with_noise)
        results.append(analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=50, seed=1)))
    with_bad, without = results
    assert [s.scene_id for s in with_bad.skipped_references] == ["R1", "R4"]
    assert with_bad.plume.n_pixels > 0
    np.testing.assert_array_equal(with_bad.delta_omega, without.delta_omega)
    np.testing.assert_array_equal(with_bad.plume.mask, without.plume.mask)
    assert with_bad.emission.q_kg_h == without.emission.q_kg_h
    assert with_bad.composite_amf_spread == without.composite_amf_spread
    assert with_bad.reference_members == without.reference_members
    assert with_bad.flags == without.flags


def test_a_left_out_day_is_stored_with_what_was_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_reference_series(monkeypatch, {"R1": "0.5", "R4": "half"})
    clouded, half = analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=50)).skipped_references
    assert (clouded.coverage, clouded.changed_fraction) == (1.0, pytest.approx(0.5))
    assert (half.coverage, half.changed_fraction) == (pytest.approx(0.5), 0.0)


# A cloud of 11 % of the chip, but 15 % of what lies within 1 km of a source in the corner.
_CORNER = (slice(0, 20), slice(0, 20))


@pytest.mark.parametrize(
    ("mode", "used_without", "used_with"),
    [("composite", ["R1", "R2", "R3", "R4", "R5"], ["R4"]), ("single", ["R1"], ["R4"])],
)
def test_a_day_clouded_at_the_source_does_not_count(
    monkeypatch: pytest.MonkeyPatch, mode: str, used_without: list[str], used_with: list[str]
) -> None:
    _install_reference_series(monkeypatch, {"R1": _CORNER, "R2": _CORNER, "R3": _CORNER})
    for source, used in ((None, used_without), (_lonlat_of(0, 0), used_with)):
        result = analyze(
            _BBOX,
            _target_scene().scene_id,
            reference_mode=mode,  # type: ignore[arg-type]
            source_lonlat=source,
            mc=McParams(n=50),
        )
        assert result.reference is not None
        days = [m.scene_id for m in result.reference_members] or [result.reference.scene_id]
        assert days == used
        assert "reference_mismatch" not in result.flags


@pytest.mark.parametrize(
    ("edges", "source", "flagged"),
    [
        ((0, 3, 6, 9), None, True),  # 15 % of the chip in the median, 10 % on each day
        ((0, 2, 4, 7), None, False),  # 12 % in the median
        ((0, 2, 4, 7), (0, 0), True),  # 14 % within 1 km of the source
    ],
)
def test_the_finished_median_is_checked_once_more(
    monkeypatch: pytest.MonkeyPatch,
    edges: tuple[int, int, int, int],
    source: tuple[int, int] | None,
    flagged: bool,
) -> None:
    """Three days pass, but each strip is clouded on two of them, so it stays in the median."""
    _install_reference_series(monkeypatch, {}, n_candidates=3)
    fetch = detect_mod.fetch_chip
    strips = [slice(a, b) for a, b in itertools.pairwise(edges)]

    def fetch_with_strips(scene: S2Scene, bbox: BBox) -> RetrievalChip:
        chip = fetch(scene, bbox)
        for i, strip in enumerate(strips, 1):
            if scene.scene_id.startswith("R") and scene.scene_id != f"R{i}":
                chip.bands["B2"][strip] += 0.3
        return chip

    monkeypatch.setattr(detect_mod, "fetch_chip", fetch_with_strips)
    result = analyze(
        _BBOX,
        _target_scene().scene_id,
        source_lonlat=_lonlat_of(*source) if source else None,
        mc=McParams(n=50),
    )
    assert len(result.reference_members) == 3
    assert ("reference_mismatch" in result.flags) is flagged


def test_a_day_that_cannot_be_downloaded_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Else the same request would give another median the next time."""
    _install_reference_series(monkeypatch, {})
    fetch = detect_mod.fetch_chip

    def broken(scene: S2Scene, bbox: BBox) -> RetrievalChip:
        if scene.scene_id == "R3":
            raise RetrievalError("no answer")
        return fetch(scene, bbox)

    monkeypatch.setattr(detect_mod, "fetch_chip", broken)
    with pytest.raises(RetrievalError, match="no answer"):
        analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=50))


@pytest.mark.parametrize(
    ("clouded", "used", "flagged"),
    [
        (["R1", "R2", "R3"], "R4", False),
        (["R2", "R3", "R4"], "R1", False),  # the search stops at R1, the others were seen before
        (["R1", "R2", "R3", "R4", "R5"], "R1", True),  # the first is as good as any
    ],
)
def test_a_composite_with_too_few_clear_days_gives_way_to_a_single_one(
    monkeypatch: pytest.MonkeyPatch, clouded: list[str], used: str, flagged: bool
) -> None:
    _refs, fetched = _install_reference_series(monkeypatch, dict.fromkeys(clouded, "0.5"))
    result = analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=50))
    assert "composite_reference_unavailable" in result.flags
    assert result.reference_mode == "single"
    assert result.reference_members == []
    assert result.reference is not None
    assert result.reference.scene_id == used
    assert [s.scene_id for s in result.skipped_references] == [d for d in clouded if d != used]
    assert ("reference_mismatch" in result.flags) is flagged
    assert fetched[1:] == ["R1", "R2", "R3", "R4", "R5"]  # no day is downloaded twice


def test_least_bad_reference_is_used_and_flagged_when_none_is_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spoil = {"R1": "half", "R2": "0.9", "R3": "0.4", "R4": "0.6", "R5": "0.8"}
    _refs, fetched = _install_reference_series(monkeypatch, spoil)
    result = analyze(_BBOX, _target_scene().scene_id, reference_mode="single", mc=McParams(n=50))
    assert result.reference is not None
    assert result.reference.scene_id == "R3"
    assert "reference_mismatch" in result.flags
    assert "incomplete_reference" not in result.flags
    assert len(result.skipped_references) == detect_mod.REFERENCE_ATTEMPTS - 1
    assert len(fetched) == 1 + detect_mod.REFERENCE_ATTEMPTS  # R6 and R7 are never fetched


def test_a_clear_reference_with_a_gap_beats_a_complete_clouded_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spoil = {"R1": "0.9", "R2": "half"}
    _install_reference_series(monkeypatch, spoil, n_candidates=2)
    result = analyze(_BBOX, _target_scene().scene_id, reference_mode="single", mc=McParams(n=50))
    assert result.reference is not None
    assert result.reference.scene_id == "R2"
    assert "incomplete_reference" in result.flags
    assert "reference_mismatch" not in result.flags


def test_explicit_reference_is_kept_but_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    _refs, fetched = _install_reference_series(monkeypatch, {"R1": "half"})
    result = analyze(_BBOX, _target_scene().scene_id, reference_scene_id="R1", mc=McParams(n=50))
    assert result.reference is not None
    assert result.reference.scene_id == "R1"
    assert "incomplete_reference" in result.flags
    assert result.skipped_references == []
    assert len(fetched) == 2


def test_a_clear_target_in_a_cloudy_tile_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    target = replace(_target_scene(), cloud_pct=95.0)
    _install_fakes(monkeypatch, target_delta=_truth_delta_omega(), target=target)
    unfiltered = detect_mod.list_scenes

    def list_scenes_with_limit(*args: object, max_cloud: float, **_k: object) -> list[S2Scene]:
        return [s for s in unfiltered(*args) if s.cloud_pct <= max_cloud]  # type: ignore[arg-type]

    monkeypatch.setattr(detect_mod, "list_scenes", list_scenes_with_limit)
    result = analyze(_BBOX, target.scene_id, mc=McParams(n=50))
    assert result.plume.n_pixels > 0


@pytest.mark.parametrize(("bright_columns", "flagged"), [(0.1, False), (0.4, True)])
def test_ground_too_bright_for_the_lut_is_flagged_blind(
    monkeypatch: pytest.MonkeyPatch, bright_columns: float, flagged: bool
) -> None:
    rng = np.random.default_rng(5)
    r11 = np.full(_SHAPE, 0.2)
    r12 = 0.2 * (1.0 + rng.normal(0.0, 0.002, _SHAPE))
    r12[:, : int(bright_columns * _SHAPE[1])] *= 1.2  # clips in both passes
    _install_fakes(monkeypatch, target_delta=np.zeros(_SHAPE))

    def fetch(scene: S2Scene, _bbox: BBox, **_k: object) -> RetrievalChip:
        return _textured_chip(scene, r11, r12 * (1.0 + rng.normal(0.0, 0.002, _SHAPE)))

    monkeypatch.setattr(detect_mod, "fetch_chip", fetch)
    result = analyze(_BBOX, _target_scene().scene_id, mc=McParams(n=20))
    assert ("blind_ground" in result.flags) is flagged


def _shape_run(
    monkeypatch: pytest.MonkeyPatch, bright: tuple[int, int], peak: float
) -> DetectionResult:
    """MBMP on a 4 km chip with a faint plume at the source; *bright* columns clip."""
    n, row, col = 200, 100, 80
    monkeypatch.setattr(sys.modules[__name__], "_SHAPE", (n, n))
    rng = np.random.default_rng(5)
    rows, cols = np.indices((n, n))
    along, across = (cols - col).astype(float), (rows - row).astype(float)
    width = 1.5 + 0.2 * np.clip(along, 0.0, None)
    plume = np.where(along >= 0, np.exp(-0.5 * (across / width) ** 2 - along / 25.0), 0.0)
    target = _target_scene()
    _install_fakes(monkeypatch, target_delta=np.zeros((n, n)))

    def fetch(scene: S2Scene, _bbox: BBox, **_k: object) -> RetrievalChip:
        r12 = 0.2 * (1.0 + rng.normal(0.0, 0.004, (n, n)))
        r12[:, slice(*bright)] *= 1.2
        if scene.scene_id == target.scene_id:
            r12 = r12 * (1.0 - peak * plume)
        return _textured_chip(scene, np.full((n, n), 0.2), r12)

    monkeypatch.setattr(detect_mod, "fetch_chip", fetch)
    grid = fetch(target, _BBOX).grid
    source = (grid.x0 + (col + 0.5) * grid.xscale, grid.y0 - (row + 0.5) * grid.yscale)
    return analyze(_BBOX, target.scene_id, source_lonlat=source, mc=McParams(n=20))


def test_a_faint_plume_at_the_source_is_found_and_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mask rule sees speckle here and gave no plume. The source test decides (§8.12)."""
    result = _shape_run(monkeypatch, (0, 0), peak=0.008)
    assert result.plume.source_hit is True
    assert result.source_score is not None
    assert result.source_score > 3.5
    assert "no_plume" not in result.flags
    assert np.isfinite(result.emission.q_kg_h)
    # The mark starts at the source (column 80) and lies downwind of it.
    assert np.nonzero(result.plume.mask)[1].min() >= 76
    # Mass, outline and the field the Lab draws belong together.
    grid = result.grid
    assert result.emission.ime_kg == pytest.approx(
        ime_kg(result.delta_omega, result.plume.mask, grid)
    )
    # The range belongs to this rate (methods §8.13).
    assert result.rate_range == source_rate_range(result.emission)
    assert result.rate_range is not None
    # The older shape test still gives the visible rate, and no hint (methods §8.5).
    assert result.shape is not None
    assert result.shape.plume_like
    assert result.shape.q90_t_h is not None
    assert "possible_plume" not in result.flags


def test_blind_ground_elsewhere_changes_neither_the_verdict_nor_the_visible_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear = _shape_run(monkeypatch, (0, 0), peak=0.0).shape
    blind = _shape_run(monkeypatch, (131, 200), peak=0.0)
    assert clear is not None
    assert clear.q90_t_h is not None
    assert blind.shape is not None
    assert blind.shape.q90_t_h is not None
    assert not blind.shape.plume_like
    assert blind.shape.q90_t_h == pytest.approx(clear.q90_t_h, rel=0.25)


def test_the_source_test_measures_a_plume_over_blind_ground_all_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It does not convert each image on its own, which is what bright ground spoils (§7)."""
    clear = _shape_run(monkeypatch, (0, 0), peak=0.05)
    blind = _shape_run(monkeypatch, (60, 125), peak=0.05)
    assert "blind_ground" in blind.flags
    assert blind.emission.q_kg_h == pytest.approx(clear.emission.q_kg_h, rel=0.1)


def test_no_visible_rate_for_a_source_on_blind_ground(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _shape_run(monkeypatch, (90, 125), peak=0.0)
    assert "blind_ground" in result.flags
    assert result.shape is None or result.shape.q90_t_h is None


def _changed_ground_run(
    monkeypatch: pytest.MonkeyPatch, *, source: tuple[int, int] | None
) -> DetectionResult:
    """Ground that got darker in B12 in patches all over, one of them over the source."""
    n = 260
    monkeypatch.setattr(sys.modules[__name__], "_SHAPE", (n, n))
    rng = np.random.default_rng(5)
    rows, cols = np.indices((n, n))
    dark = np.zeros((n, n))
    for row, col in [(132, 122), *rng.integers(0, n, (14, 2)).tolist()]:
        size = rng.uniform(8, 16)
        dark += 0.12 * np.exp(-0.5 * (np.hypot(rows - row, cols - col) / size) ** 4)
    target = _target_scene()
    _install_fakes(monkeypatch, target_delta=np.zeros((n, n)))

    def fetch(scene: S2Scene, _bbox: BBox, **_k: object) -> RetrievalChip:
        r12 = 0.2 * (1.0 + rng.normal(0.0, 0.004, (n, n)))
        if scene.scene_id == target.scene_id:
            r12 = r12 * np.exp(-dark)
        return _textured_chip(scene, np.full((n, n), 0.2), r12)

    monkeypatch.setattr(detect_mod, "fetch_chip", fetch)
    return analyze(
        _BBOX,
        target.scene_id,
        source_lonlat=_lonlat_of(*source) if source else None,
        mc=McParams(n=20),
    )


def test_a_mark_that_is_no_plume_from_the_source_gets_no_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changed ground under the source, which the mask rule measured as a large plume (§8.12)."""
    result = _changed_ground_run(monkeypatch, source=(130, 120))
    assert result.source_score is not None
    assert "source_mark_rejected" in result.flags
    assert "no_plume" in result.flags
    assert result.plume.n_pixels == 0
    assert np.isnan(result.emission.q_kg_h)
    assert result.rate_range is None


def test_without_a_source_the_mask_rule_still_decides_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _changed_ground_run(monkeypatch, source=None)
    assert result.source_score is None
    assert result.plume.n_pixels > 0
    assert "source_mark_rejected" not in result.flags
    # The range was measured on outlines of the source test and says nothing about this one.
    assert np.isfinite(result.emission.q_kg_h)
    assert result.rate_range is None
