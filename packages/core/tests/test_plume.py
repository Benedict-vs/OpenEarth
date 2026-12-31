"""Stage 4 — plume masking (offline)."""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
import pytest

from openearth.ee.pixels import GridSpec, grid_for
from openearth.geometry import BBox
from openearth.methane.plume import (
    detect_plume,
    distance_to_mask_m,
    mask_centroid,
    mask_outline_geojson,
    outlines_overlap,
    pixel_area_m2,
    robust_sigma,
)


def _grid(shape: tuple[int, int], lat: float = 38.0) -> GridSpec:
    # A ~20 m grid centered near *lat* sized to *shape*.
    h, w = shape
    bbox = BBox(54.0, lat - 0.005, 54.0 + 0.006, lat + 0.005)
    g = grid_for(bbox, 20)
    return GridSpec(x0=g.x0, y0=g.y0, xscale=g.xscale, yscale=g.yscale, width=w, height=h)


def _gauss(shape: tuple[int, int], cr: float, cc: float, sigma: float, amp: float) -> np.ndarray:
    rows, cols = np.indices(shape)
    return amp * np.exp(-(((rows - cr) ** 2 + (cols - cc) ** 2) / (2 * sigma**2)))


# ── robust_sigma / pixel_area_m2 ──


def test_robust_sigma_matches_std_for_gaussian() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(0.0, 2.0, 20000)
    assert robust_sigma(x) == pytest.approx(2.0, rel=0.05)


def test_robust_sigma_nan_aware() -> None:
    x = np.array([1.0, 2.0, np.nan, 3.0, 4.0, np.nan])
    assert np.isfinite(robust_sigma(x))


def test_pixel_area_at_lat38() -> None:
    grid = _grid((32, 32), lat=38.0)
    # Built at ~20 m square, so ~400 m² per pixel.
    assert pixel_area_m2(grid) == pytest.approx(400.0, abs=2.0)


# ── detect_plume ──


def test_recovers_gaussian_plume_area_within_25pct() -> None:
    rng = np.random.default_rng(1)
    shape = (80, 80)
    noise_sigma = 0.02
    signal = _gauss(shape, 40, 40, 6.0, amp=10 * noise_sigma)
    field = signal + rng.normal(0.0, noise_sigma, shape)
    grid = _grid(shape)

    result = detect_plume(field, grid, k_sigma=2.0)
    # Noiseless truth: pixels whose signal alone clears the k·σ threshold.
    truth = int(np.count_nonzero(signal >= 2.0 * noise_sigma))
    assert result.n_pixels == pytest.approx(truth, rel=0.25)
    assert result.area_m2 == pytest.approx(result.n_pixels * pixel_area_m2(grid))


def test_median_centered_threshold_is_offset_invariant() -> None:
    """A uniform background offset must not change the mask (fix 4a / Tier 1 F5).

    median + k·σ is shift-equivariant, so the boolean mask is bit-identical; the
    old ``field ≥ k·σ`` (measured from zero) engulfed the whole field once the
    offset cleared k·σ.
    """
    rng = np.random.default_rng(7)
    shape = (60, 60)
    base_field = _gauss(shape, 30, 30, 5.0, amp=0.4) + rng.normal(0.0, 0.02, shape)
    grid = _grid(shape)

    base = detect_plume(base_field, grid, k_sigma=2.0)
    offset = detect_plume(base_field + 0.3, grid, k_sigma=2.0)
    assert base.n_pixels > 0
    assert np.array_equal(base.mask, offset.mask)  # exactly invariant

    # The old zero-threshold behaviour would over-detect: +0.3 ≫ k·σ (σ ≈ 0.02),
    # so thresholding from zero flags essentially the whole field.
    shifted = base_field + 0.3
    over = int(np.count_nonzero(shifted >= 2.0 * robust_sigma(shifted)))
    assert over > 5 * base.n_pixels


def test_salt_noise_only_yields_empty_mask() -> None:
    rng = np.random.default_rng(2)
    shape = (64, 64)
    field = rng.normal(0.0, 1e-3, shape)
    # A dozen isolated hot pixels — opening must erase them.
    for r, c in rng.integers(0, 64, (12, 2)):
        field[r, c] = 1.0
    result = detect_plume(field, _grid(shape), k_sigma=2.0)
    assert result.n_pixels == 0
    assert not result.mask.any()


def test_min_area_filter_drops_small_components() -> None:
    shape = (40, 40)
    b = 0.01
    # A deterministic ±b checkerboard gives a nonzero robust σ (=1.4826·b) while
    # every background pixel stays below the k·σ threshold — so the only
    # above-threshold component is the injected 4-px blob (no noisy adjacency).
    rows, cols = np.indices(shape)
    field = np.where((rows + cols) % 2 == 0, b, -b).astype(float)
    field[5:7, 5:7] = 1.0  # a 4-px blob
    grid = _grid(shape)
    # min_area 5 drops the 4-px blob → empty.
    assert detect_plume(field, grid, k_sigma=2.0, min_area_px=5, opening=False).n_pixels == 0
    # min_area 3 keeps it.
    assert detect_plume(field, grid, k_sigma=2.0, min_area_px=3, opening=False).n_pixels == 4


def test_opening_removes_speckle_preserves_plume() -> None:
    shape = (48, 48)
    field = np.full(shape, 0.0)
    field[20:25, 20:25] = 1.0  # a solid 25-px plume
    for r, c in [(2, 2), (2, 40), (40, 2), (40, 40), (10, 30)]:
        field[r, c] = 1.0  # single-pixel speckle
    field += np.random.default_rng(4).normal(0.0, 1e-3, shape)
    result = detect_plume(field, _grid(shape), k_sigma=2.0, opening=True)
    assert result.mask[22, 22]
    assert not result.mask[2, 2]  # speckle gone
    assert result.n_pixels == pytest.approx(25, abs=3)


def test_component_selection_source_window_vs_peak() -> None:
    shape = (60, 60)
    field = np.zeros(shape)
    field += _gauss(shape, 15, 15, 3.0, amp=1.0)  # dimmer plume near (15,15)
    field += _gauss(shape, 45, 45, 3.0, amp=3.0)  # brighter plume near (45,45)
    field += np.random.default_rng(5).normal(0.0, 1e-3, shape)
    grid = _grid(shape)

    # No source → the peak (brighter) component.
    peak = detect_plume(field, grid, k_sigma=2.0)
    assert peak.mask[45, 45]
    assert not peak.mask[15, 15]

    # Source window over the dimmer plume selects it instead.
    src = detect_plume(field, grid, k_sigma=2.0, source_rc=(15, 15))
    assert src.mask[15, 15]
    assert not src.mask[45, 45]
    assert (peak.source_hit, src.source_hit) == (None, True)

    # A source over empty ground: the peak fallback still picks the far blob, but
    # now says so (it used to be indistinguishable from a source-anchored plume).
    away = detect_plume(field, grid, k_sigma=2.0, source_rc=(5, 50))
    assert away.mask[45, 45]
    assert away.source_hit is False


# ── mask_outline_geojson ──


def test_mask_outline_geojson_within_bbox_and_closed() -> None:
    shape = (30, 30)
    grid = _grid(shape)
    mask = np.zeros(shape, dtype=bool)
    mask[10:15, 10:15] = True
    fc = mask_outline_geojson(mask, grid)
    assert fc["type"] == "FeatureCollection"
    geom = fc["features"][0]["geometry"]
    assert geom["type"] == "MultiPolygon"
    ring = geom["coordinates"][0][0]
    assert ring[0] == ring[-1]  # closed
    west, east = grid.x0, grid.x0 + grid.width * grid.xscale
    south, north = grid.y0 - grid.height * grid.yscale, grid.y0
    for lon, lat in ring:
        assert west - 1e-9 <= lon <= east + 1e-9
        assert south - 1e-9 <= lat <= north + 1e-9


def test_outlines_overlap_compares_ground_not_pixels() -> None:
    grid = _grid((40, 40))
    ring = np.zeros((40, 40), dtype=bool)
    ring[5:25, 5:25] = True
    ring[10:20, 10:20] = False  # a hole

    def outline_of(rows: slice, cols: slice, on: GridSpec = grid) -> dict[str, Any]:
        mask = np.zeros((40, 40), dtype=bool)
        mask[rows, cols] = True
        return mask_outline_geojson(mask, on)

    a = mask_outline_geojson(ring, grid)
    assert outlines_overlap(a, outline_of(slice(24, 30), slice(24, 30)))  # one shared pixel
    assert not outlines_overlap(a, outline_of(slice(25, 30), slice(25, 30)))  # corners touch
    assert not outlines_overlap(a, outline_of(slice(13, 16), slice(13, 16)))  # inside the hole
    # Another run's grid can start elsewhere: the same rows and columns are other ground.
    shifted = dataclasses.replace(grid, x0=grid.x0 + 30.4 * grid.xscale)
    assert not outlines_overlap(a, outline_of(slice(5, 25), slice(5, 25), shifted))
    assert outlines_overlap(
        outline_of(slice(5, 25), slice(30, 36)), outline_of(slice(5, 25), slice(2, 4), shifted)
    )
    # Two parallel diagonals fill the same bounding box and share nothing.
    diagonal, beside = np.eye(40, dtype=bool), np.eye(40, k=3, dtype=bool)
    assert not outlines_overlap(
        mask_outline_geojson(diagonal, grid), mask_outline_geojson(beside, grid)
    )
    # Every polygon counts, not only the first.
    pieces = np.zeros((40, 40), dtype=bool)
    pieces[1:3, 1:3] = pieces[12:14, 5:8] = pieces[30:33, 30:33] = True  # the second is on the ring
    assert outlines_overlap(a, mask_outline_geojson(pieces, grid))
    assert outlines_overlap(mask_outline_geojson(pieces, grid), a)
    assert not outlines_overlap(a, None)
    assert not outlines_overlap(outline_of(slice(0), slice(0)), a)


def test_mask_outline_geojson_empty_mask() -> None:
    grid = _grid((10, 10))
    fc = mask_outline_geojson(np.zeros((10, 10), dtype=bool), grid)
    assert fc["features"] == []


def test_mask_centroid_is_the_pixel_weighted_plume_centre() -> None:
    # Two blobs of different size plus a hole: the centroid must equal the mean of
    # the masked pixel centres, not the chip centre or a vertex average.
    grid = _grid((40, 40))
    mask = np.zeros((40, 40), dtype=bool)
    mask[2:12, 3:13] = True  # 100 px, upper-left
    mask[5:7, 5:7] = False  # a 4-px hole
    mask[30:34, 30:36] = True  # 24 px, lower-right
    rows, cols = np.nonzero(mask)
    lon_px = grid.x0 + (cols + 0.5) * grid.xscale
    lat_px = grid.y0 - (rows + 0.5) * grid.yscale  # yscale is a magnitude; lat falls by row
    lat, lon = mask_centroid(mask_outline_geojson(mask, grid))  # type: ignore[misc]
    assert lat == pytest.approx(lat_px.mean(), abs=1e-9)
    assert lon == pytest.approx(lon_px.mean(), abs=1e-9)


def test_mask_centroid_none_for_empty_mask() -> None:
    grid = _grid((10, 10))
    assert mask_centroid(mask_outline_geojson(np.zeros((10, 10), bool), grid)) is None
    assert mask_centroid(None) is None


def test_distance_to_mask_m() -> None:
    grid = _grid((40, 40))
    mask = np.zeros((40, 40), dtype=bool)
    mask[10, 30] = True
    # Source at the centre of pixel (10, 20): 10 columns west of the masked pixel.
    lon = grid.x0 + 20.5 * grid.xscale
    lat = grid.y0 - 10.5 * grid.yscale
    expected = 10 * grid.xscale * 111_320.0 * np.cos(np.radians(lat))
    assert distance_to_mask_m(mask, grid, lon, lat) == pytest.approx(expected, rel=1e-3)
    assert distance_to_mask_m(np.zeros((40, 40), bool), grid, lon, lat) is None


# ── source anchoring through a thin neck ──


def _necked_plume(shape: tuple[int, int] = (60, 60), *, gap: bool = False) -> np.ndarray:
    """A plume body at rows/cols 28-36, joined to a source at (30, 10) by a 1-px neck."""
    field = np.random.default_rng(6).normal(0.0, 0.01, shape)
    field[28:37, 28:37] = 1.0
    field[30, 10:28] = 1.0
    if gap:
        field[30, 18:21] = 0.0
    field[48:56, 48:56] = 5.0  # a stronger, unrelated blob: the peak fallback's pick
    return field


def test_plume_cut_from_its_source_by_the_opening_is_linked_not_lost() -> None:
    field = _necked_plume()
    result = detect_plume(field, _grid(field.shape), source_rc=(30, 10))
    assert (result.source_hit, result.source_linked) == (True, True)
    assert result.mask[32, 32]
    assert not result.mask[52, 52]
    # The footprint stays the opened one: the neck decides the anchoring only.
    assert not result.mask[30, 15]


def test_unconnected_plume_is_not_linked_to_the_source() -> None:
    field = _necked_plume(gap=True)
    result = detect_plume(field, _grid(field.shape), source_rc=(30, 10))
    assert (result.source_hit, result.source_linked) == (False, False)
    assert result.mask[52, 52]  # peak fallback, as before


def test_thin_trail_alone_is_not_a_plume_at_the_source() -> None:
    # Above-threshold pixels at the source with no 3-px-wide body anywhere on them
    # (seen on a zero-release control scene) must not count as a detection there.
    field = _necked_plume()
    field[28:37, 28:37] = 0.0
    result = detect_plume(field, _grid(field.shape), source_rc=(30, 10))
    assert (result.source_hit, result.source_linked) == (False, False)


def test_direct_hit_ignores_what_the_neck_would_add() -> None:
    field = _necked_plume()
    field[28:33, 8:13] = 1.0  # a solid blob at the source itself
    result = detect_plume(field, _grid(field.shape), source_rc=(30, 10))
    assert (result.source_hit, result.source_linked) == (True, False)
    assert result.mask[30, 10]
    assert not result.mask[32, 32]


def test_without_a_source_nothing_is_linked() -> None:
    field = _necked_plume()
    result = detect_plume(field, _grid(field.shape))
    assert (result.source_hit, result.source_linked) == (None, False)
    assert result.mask[52, 52]
