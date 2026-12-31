"""UNEP's plume table: parsing, sources, same-image matching (offline, invented rows)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import openearth.methane as methane
from openearth.ee.pixels import GridSpec
from openearth.methane.unep import list_sources, parse_table, same_image_plumes

_HEADER = (
    "id_plume,id_source,tile,tile_date,satellite,lat,lon,ch4_fluxrate,ch4_fluxrate_std,geometry"
)
_WKT = '"MULTIPOLYGON (((10.0 50.0, 10.01 50.0, 10.01 50.01, 10.0 50.0)))"'
_S2 = "S2B_MSIL1C_20240106T100029_N0511_R122_T32UNA_20240106T123445"
_ROWS = [
    f"p1,a,{_S2},2024-01-06 10:00:29+00:00,S2B,50.0,10.0,4000,1000,{_WKT}",
    f"p2,a,LC08_L1TP_190040_20240616_20240616_02_RT,2024-06-16 09:50:00+00:00,LC08,"
    f"50.0,10.0,8000,2000,{_WKT}",
    f"p3,b,LC09_L1TP_190040_20240101_20240101_02_T1,2024-01-01 09:50:00+00:00,LC09,"
    f"51.0,11.0,1000,500,{_WKT}",
]
_GRID = GridSpec(
    crs="EPSG:4326", x0=9.95, y0=50.05, xscale=0.0002, yscale=0.0002, width=500, height=500
)


def _plumes() -> list:
    return parse_table([_HEADER, *_ROWS])


def test_table_is_read_with_rates_in_kg_h_and_only_sentinel2_datatakes() -> None:
    first, second, _ = _plumes()
    assert (first.q_kg_h, first.q_sigma_kg_h) == (4000.0, 1000.0)
    assert first.datatake == "20240106T100029"
    assert first.outline == [[(10.0, 50.0), (10.01, 50.0), (10.01, 50.01), (10.0, 50.0)]]
    assert second.datatake is None


def test_a_changed_format_is_an_error() -> None:
    with pytest.raises(KeyError):
        parse_table(["id_plume,lat", "p1,50.0"])


def test_sources_sum_up_their_plumes() -> None:
    a, b = list_sources(_plumes())
    assert (a.source_id, a.n_plumes, a.q_median_kg_h) == ("a", 2, 6000.0)
    assert a.last.date().isoformat() == "2024-06-16"  # Landsat
    assert a.last_sentinel2 is not None
    assert a.last_sentinel2.date().isoformat() == "2024-01-06"
    assert b.last_sentinel2 is None


def test_only_the_same_datatake_inside_the_area_matches() -> None:
    plumes = _plumes()
    other_tile = "20240106T100029_20240106T100025_T32UPA"
    assert [p.plume_id for p in same_image_plumes(plumes, other_tile, _GRID)] == ["p1"]
    later_that_day = "20240106T114429_20240106T114425_T32UNA"
    assert same_image_plumes(plumes, later_that_day, _GRID) == []
    elsewhere = GridSpec(
        crs="EPSG:4326", x0=10.5, y0=50.05, xscale=0.0002, yscale=0.0002, width=500, height=500
    )
    assert same_image_plumes(plumes, other_tile, elsewhere) == []


def test_the_retrieval_never_imports_unep() -> None:
    # The comparison is worth nothing once our own numbers depend on theirs.
    for path in Path(methane.__file__).parent.glob("*.py"):
        if path.name == "unep.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import | ast.ImportFrom):
                imported = f"{getattr(node, 'module', '')} {[a.name for a in node.names]}"
                assert "unep" not in imported, path.name
