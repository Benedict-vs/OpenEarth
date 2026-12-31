"""Regressions from the 2026-12 bug sweep (offline; Earth Engine faked)."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import ee
import numpy as np
import pytest
import rasterio
from PIL import Image

import openearth.export as export_mod
import openearth.timelapse as tl
from openearth.catalog import clear_user_datasets, get_dataset, register_dataset
from openearth.catalog.loader import load_catalog_dir, parse_dataset_toml
from openearth.ee.pixels import GridSpec
from openearth.errors import EmptyCollectionError
from openearth.export import export_geotiff
from openearth.geometry import BBox
from openearth.methane.ime import McParams, quantify
from openearth.methane.wind import WindSample
from openearth.providers import get_compare_image
from openearth.timelapse import AnnotationOptions, PostOptions, render_frames
from openearth.timelapse_movie import encode_movie
from openearth.timelapse_windows import FrameWindow

BBOX = BBox(0.0, 0.0, 1.0, 1.0)


def _png(w: int, h: int, color: tuple[int, int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def _windows(n: int) -> list[FrameWindow]:
    return [
        FrameWindow(i, date(2024, 1, 1 + i), date(2024, 1, 1 + i), f"2024-01-{i + 1:02d}")
        for i in range(n)
    ]


def _render(windows: list[FrameWindow], out_dir: Path, **kw: Any) -> tl.FrameManifest:
    args: dict[str, Any] = {
        "max_dim": 32,
        "even_dims": True,
        "vis_min": 0.0,
        "vis_max": 0.3,
        "annotations": AnnotationOptions(),
    }
    args.update(kw)
    dataset, product = args.pop("key", ("s2", "RGB"))
    roi = args.pop("roi", BBOX)
    return render_frames(dataset, product, roi, windows, out_dir=out_dir, **args)


# ── timelapse ────────────────────────────────────────────────────


@pytest.mark.parametrize(("key", "vis"), [(("s2", "RGB"), None), (("s2", "NDVI"), None)])
def test_frame_window_last_day_is_composited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: tuple[str, str], vis: None
) -> None:
    """Windows are inclusive, EE's filterDate end is not: a one-day window must not be empty."""
    spans: list[tuple[date, date]] = []

    def build(product: str, roi: object, start: date, end: date, **kw: object) -> object:
        spans.append((start, end))
        return object()

    monkeypatch.setattr(tl, "build_composite", build)
    monkeypatch.setattr(tl, "thumb_url", lambda *a, **k: "http://fake")
    monkeypatch.setattr(tl, "rgb_range_stats", lambda *a, **k: (0.0, 0.3))
    monkeypatch.setattr(tl, "compute_vis_range", lambda *a, **k: (0.0, 1.0))

    # vis None → the exposure / vis-range probes run too, and must see the same days.
    _render(
        _windows(2),
        tmp_path,
        key=key,
        vis_min=vis,
        vis_max=vis,
        fetch=lambda url: _png(8, 8, (9, 9, 9, 255)),
    )
    assert set(spans) <= {
        (date(2024, 1, 1), date(2024, 1, 2)),
        (date(2024, 1, 2), date(2024, 1, 3)),
    }
    assert len(set(spans)) == 2


def test_gap_fill_cap_counts_empty_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hole may borrow a pixel ≤ 2 windows old, and windows with no scene are windows."""
    windows = _windows(5)

    def build(product: str, roi: object, start: date, end: date, **kw: object) -> object:
        return start

    def thumb(image: date, *a: object, **k: object) -> str:
        if image in {w.start for w in windows[1:4]}:
            raise EmptyCollectionError("no scene")
        return f"http://fake/{image.isoformat()}"

    def fetch(url: str) -> bytes:
        first = url.endswith(windows[0].start.isoformat())
        return _png(32, 32, (200, 100, 50, 255) if first else (0, 0, 0, 0))

    monkeypatch.setattr(tl, "build_composite", build)
    monkeypatch.setattr(tl, "thumb_url", thumb)
    manifest = _render(windows, tmp_path, post=PostOptions(gap_fill=True), fetch=fetch)

    last = manifest.results[-1]
    assert last.status == "rendered"
    assert last.filled_fraction == 0.0  # the only donor is 4 windows old


def test_gif_frame_delay_stays_above_browser_floor(tmp_path: Path) -> None:
    """Browsers play ≤ 10 ms GIF delays at 100 ms: smoothing must not slow a GIF tenfold."""
    frames = []
    for i in range(4):
        path = tmp_path / f"f{i}.png"
        Image.new("RGB", (8, 8), (60 * i, 0, 0)).save(path)
        frames.append(path)
    out = tmp_path / "m.gif"
    encode_movie(frames, out, fmt="gif", fps=24, tween=4)  # 120 fps nominal

    with Image.open(out) as im:
        delays = []
        for i in range(im.n_frames):  # type: ignore[attr-defined]
            im.seek(i)
            delays.append(im.info["duration"])
    assert min(delays) >= 20
    assert sum(delays) == pytest.approx(4 * 1000 / 24, rel=0.35)  # pacing kept


# ── export ───────────────────────────────────────────────────────


class _MaskedImage:
    """An EE image whose pixels are all masked; ``unmask`` decides what is delivered."""

    def __init__(self, fill: float = 0.0) -> None:
        self.fill = fill

    def unmask(self, value: float, sameFootprint: bool = True) -> _MaskedImage:
        assert sameFootprint is False  # pixels outside the footprint are no-data too
        return _MaskedImage(value)


def _fake_masked_pixels(request: dict[str, Any]) -> np.ndarray:
    dims = request["grid"]["dimensions"]
    out = np.zeros((dims["height"], dims["width"]), dtype=np.dtype([("NDVI", "<f4")]))
    out["NDVI"] = request["expression"].fill
    return out


def test_windowed_export_writes_masked_pixels_as_nodata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export_mod, "FAST_PATH_MAX_BYTES", 0)
    monkeypatch.setattr(ee.data, "computePixels", _fake_masked_pixels)
    dest = tmp_path / "out.tif"
    ndvi = get_dataset("s2").get("NDVI")
    export_geotiff(_MaskedImage(), ndvi, BBox(0, 0, 0.01, 0.01), 100, dest)  # type: ignore[arg-type]
    with rasterio.open(dest) as src:
        assert np.isnan(src.read(1)).all()


def test_interrupted_export_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export_mod, "FAST_PATH_MAX_BYTES", 0)
    monkeypatch.setattr(ee.data, "computePixels", _fake_masked_pixels)

    def cancel(done: int, total: int) -> None:
        raise RuntimeError("cancelled")

    ndvi = get_dataset("s2").get("NDVI")
    with pytest.raises(RuntimeError, match="cancelled"):
        export_geotiff(
            _MaskedImage(),  # type: ignore[arg-type]
            ndvi,
            BBox(0, 0, 0.01, 0.01),
            100,
            tmp_path / "out.tif",
            on_progress=cancel,
        )
    assert list(tmp_path.iterdir()) == []


# ── quantification ───────────────────────────────────────────────


def test_quantify_survives_a_plume_every_mc_threshold_misses() -> None:
    """A faint plume kept at a low display k but at no Monte-Carlo k used to crash."""
    rng = np.random.default_rng(0)
    field = rng.normal(0.0, 1.0, (60, 60))
    field[25:35, 25:35] = 2.0
    grid = GridSpec(54.0, 38.0, 2.3e-4, 1.8e-4, 60, 60)
    wind = WindSample.from_uv(datetime(2018, 6, 19, tzinfo=UTC), 4.0, 0.0, "test")
    est, plume = quantify(
        field, grid, wind, 1.5, k_sigma=1.0, source_rc=(30, 30), mc=McParams(n=50, k_grid=(8.0,))
    )
    assert plume.n_pixels > 0
    assert np.isnan(est.q_kg_h)
    assert est.histogram == {"edges": [], "counts": []}
    assert est.ime_kg > 0.0  # what was measured is still reported
    assert est.mask_npx_by_k == {"8": 0}


# ── user catalog ─────────────────────────────────────────────────

_TOML = """
[dataset]
id = "mine"
title = "Mine"
collection_id = "A/B"
attribution = "me"
default_scale_m = 100

[products.RAW]
name = "Raw"
vis_min = 0.0
vis_max = 1.0
valid_min = 0.0
valid_max = 1.0
display_unit = "x"

[products.DIFF]
name = "Diff"
bands = ["{band}"]
expression = "post_{band} - pre_{band}"
needs_ref = true
vis_min = -1.0
vis_max = 1.0
valid_min = -1.0
valid_max = 1.0
display_unit = "x"
"""


def test_unreadable_catalog_file_does_not_break_startup(tmp_path: Path) -> None:
    (tmp_path / "a.toml").write_bytes(b"\xff\xfe\x00bad")
    (tmp_path / "b.toml").mkdir()
    (tmp_path / "c.toml").write_text(_TOML.replace("{band}", "RAW"))
    assert list(load_catalog_dir(tmp_path)) == ["mine"]


class _FakeCollection:
    """Records the filter chain; every step returns itself."""

    def __init__(self, sink: dict[str, Any]) -> None:
        self.sink = sink

    def select(self, bands: Any) -> _FakeCollection:
        self.sink.setdefault("selected", []).append(bands)
        return self

    def expression(self, expr: str, band_map: dict[str, Any]) -> _FakeCollection:
        self.sink["keys"] = sorted(band_map)
        return self

    def __getattr__(self, name: str) -> Any:
        return lambda *a, **k: self


def test_user_compare_product_over_raw_bands_renders(monkeypatch: pytest.MonkeyPatch) -> None:
    """``bands`` may be raw band names: they used to be looked up as products (KeyError)."""
    sink: dict[str, Any] = {}
    monkeypatch.setattr(ee, "ImageCollection", lambda cid: _FakeCollection(sink))
    monkeypatch.setattr(ee, "Date", lambda *a: "date")
    monkeypatch.setattr(BBox, "to_ee_geometry", lambda self: "geom")
    register_dataset(parse_dataset_toml(_TOML.replace("{band}", "B7")))
    try:
        get_compare_image(
            "DIFF", BBOX, "2023-06-01", "2023-07-01", "2024-06-01", "2024-07-01", source="mine"
        )
    finally:
        clear_user_datasets()
    assert sink["keys"] == ["post_B7", "pre_B7"]
    assert sink["selected"] == [["B7"], ["B7"]]
