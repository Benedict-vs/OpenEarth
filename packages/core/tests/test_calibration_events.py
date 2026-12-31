"""Stage 1a — calibration event set validation (offline, zero Earth Engine).

Guards the committed ``scripts/data/calibration_events.json`` against the
curation criteria in docs/phase3.5-execution-plan.md: same-scene S2 events with
provenance, N ≥ 10, per-site cap, region diversity, valid bboxes.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openearth.geometry import BBox
from openearth.methane import conversion

_REPO_ROOT = Path(__file__).resolve().parents[3]
_EVENTS_PATH = _REPO_ROOT / "scripts" / "data" / "calibration_events.json"


def _load_harness():  # type: ignore[no-untyped-def]
    path = _REPO_ROOT / "scripts" / "calibration_harness.py"
    spec = importlib.util.spec_from_file_location("calibration_harness", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MIN_EVENTS = 10
_MAX_PER_SITE = 3
_MIN_REGIONS = 4
_METHODS = {"mbsp", "mbmp"}
_ID_SOURCE_RE = re.compile(r"id_source=([0-9a-f-]+)")


@pytest.fixture(scope="module")
def events() -> list[dict[str, object]]:
    with open(_EVENTS_PATH) as fh:
        data = json.load(fh)
    assert data["version"] == 1
    return data["events"]  # type: ignore[no-any-return]


def _site_key(event: dict[str, object]) -> str:
    """A stable per-source key: the MARS id_source when present, else the event id."""
    match = _ID_SOURCE_RE.search(str(event.get("source_ref", "")))
    return match.group(1) if match else str(event["id"])


def test_unep_events_carry_their_licence() -> None:
    # CC BY-NC-SA asks for creator, source, licence and changes; the repository itself is MIT.
    data = json.loads(_EVENTS_PATH.read_text(encoding="utf-8"))
    licence = data["third_party_license"]
    assert licence["license"] == "CC-BY-NC-SA-4.0"
    assert all(licence[k] for k in ("creator", "dataset_url", "license_url", "changes"))
    n_unep = sum(e["source"] == "mars_s2l" for e in data["events"])
    assert licence["changes"].startswith(f"{n_unep} plumes")
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert licence["license_url"] in readme
    assert licence["dataset_url"] in readme


def test_file_parses_and_has_enough_events(events: list[dict[str, object]]) -> None:
    assert len(events) >= _MIN_EVENTS


def test_ids_unique(events: list[dict[str, object]]) -> None:
    ids = [e["id"] for e in events]
    assert len(ids) == len(set(ids))


def test_methods_valid(events: list[dict[str, object]]) -> None:
    assert all(e["method"] in _METHODS for e in events)


def test_bboxes_construct_valid(events: list[dict[str, object]]) -> None:
    for e in events:
        west, south, east, north = e["bbox"]  # type: ignore[misc]
        bbox = BBox(west=west, south=south, east=east, north=north)
        # source must fall inside the analysis bbox
        lon, lat = e["lon"], e["lat"]
        assert bbox.west <= lon <= bbox.east  # type: ignore[operator]
        assert bbox.south <= lat <= bbox.north  # type: ignore[operator]


def test_mbsp_rows_have_source_lonlat(events: list[dict[str, object]]) -> None:
    for e in events:
        if e["method"] == "mbsp":
            assert e["source_lonlat"] is not None
            assert len(e["source_lonlat"]) == 2  # type: ignore[arg-type]


def test_published_values_present_and_positive(events: list[dict[str, object]]) -> None:
    for e in events:
        assert isinstance(e["published_q_t_h"], (int, float))
        assert e["published_q_t_h"] > 0  # type: ignore[operator]
        assert isinstance(e["published_sigma_t_h"], (int, float))
        assert e["published_sigma_t_h"] > 0  # type: ignore[operator]
        assert str(e["published_instrument"]).startswith("Sentinel-2")
        assert e["source_ref"]  # non-empty provenance string


def test_per_site_cap(events: list[dict[str, object]]) -> None:
    counts: dict[str, int] = {}
    for e in events:
        key = _site_key(e)
        counts[key] = counts.get(key, 0) + 1
    worst = max(counts.values())
    assert worst <= _MAX_PER_SITE, f"a site has {worst} events (cap {_MAX_PER_SITE}): {counts}"


def test_region_diversity(events: list[dict[str, object]]) -> None:
    regions = {str(e["region"]) for e in events}
    assert len(regions) >= _MIN_REGIONS


def test_rate_span(events: list[dict[str, object]]) -> None:
    rates = [float(e["published_q_t_h"]) for e in events]  # type: ignore[arg-type]
    # published rates should span roughly 5–30 t/h (a model, not a site, calibration)
    assert min(rates) <= 6.0
    assert max(rates) >= 20.0


def test_reference_pinned_for_mbmp_when_degenerate(events: list[dict[str, object]]) -> None:
    # MBMP events either pin a reference id or explicitly allow auto (None) — but any
    # event whose notes flag an orbit-degenerate auto pick MUST pin the reference.
    for e in events:
        if "degenerate" in str(e.get("notes", "")):
            assert e["reference_scene_id"] is not None


# The aggregate-diagnostic math (slope_through_origin, median_ratio, log_scatter,
# theil_sen_slope, spearman) moved to openearth.methane.metrics in Phase 9 Stage 1
# and is unit-tested in test_metrics.py; the harness re-exports them, so the schema
# tests below still exercise aggregates() end-to-end.


# ── Stage 1b: frozen baseline (version-coupled to the packaged LUT) ──


def _current_baseline_path() -> Path:
    version = conversion.load_lut().version
    return _REPO_ROOT / "scripts" / "data" / f"calibration_baseline_v{version}.json"


def test_baseline_couples_to_packaged_lut_version() -> None:
    # A baseline MUST exist for whatever LUT the package currently ships, and its stamped
    # lut_version must match. This forcibly fails the suite whenever the LUT bumps until the
    # baseline is regenerated — the mechanism that keeps the Stage 3 LUT swap honest.
    path = _current_baseline_path()
    version = conversion.load_lut().version
    assert path.exists(), f"no calibration baseline for packaged LUT v{version} — regenerate it"
    with open(path) as fh:
        baseline = json.load(fh)
    assert baseline["lut_version"] == version


def test_committed_baseline_schema_and_consistency() -> None:
    path = _current_baseline_path()
    if not path.exists():  # covered by the coupling test above; skip schema check if absent
        pytest.skip("baseline for the packaged LUT not present")
    with open(path) as fh:
        baseline = json.load(fh)
    assert baseline["mc_seed"] == 0
    quantified = [r for r in baseline["events"] if not r["excluded"]]
    assert len(quantified) >= _MIN_EVENTS
    assert baseline["aggregates"]["n_quantified"] == len(quantified)
    for r in quantified:
        assert r["q_ours_t_h"] is not None
        assert r["q_ours_t_h"] > 0
    for r in baseline["events"]:
        if r["excluded"]:
            assert r["exclusion_reason"]


# ── The mask must be on the published plume ──


def _overlap_case() -> tuple[object, object, str]:
    """A 10x10 grid of 1-degree pixels and an outline over columns 2-5, rows 2-3."""
    from openearth.ee.pixels import GridSpec

    grid = GridSpec(x0=0.0, y0=10.0, xscale=1.0, yscale=1.0, width=10, height=10)
    return _load_harness(), grid, "MULTIPOLYGON (((2.1 7.9, 5.9 7.9, 5.9 6.1, 2.1 6.1, 2.1 7.9)))"


def test_outline_overlap_measures_both_shares() -> None:
    harness, grid, wkt = _overlap_case()
    outline = harness.parse_outline(wkt)  # type: ignore[attr-defined]
    mask = np.zeros((10, 10), dtype=bool)
    mask[2, 4:8] = True  # two of four pixels inside, two of the outline's eight covered
    inside, covered = harness.outline_overlap(mask, grid, outline)  # type: ignore[attr-defined]
    assert inside == pytest.approx(0.5)
    assert covered == pytest.approx(0.25)


def test_outline_parser_reads_every_polygon() -> None:
    harness, _grid, _wkt = _overlap_case()
    rings = harness.parse_outline(  # type: ignore[attr-defined]
        "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 0)), ((5 5, 6 5, 6 6, 5 5)))"
    )
    assert [ring[0] for ring in rings] == [(0.0, 0.0), (5.0, 5.0)]


@pytest.mark.parametrize(
    ("has_outline", "mask_col", "source_hit", "counted"),
    [
        (True, 4, False, True),  # off the listed position but on the published plume
        (True, 8, True, False),  # at the source, yet not on the published plume
        (False, 8, True, True),  # no outline: the source decides
        (False, 4, False, False),
    ],
)
def test_run_event_counts_only_masks_on_the_plume(
    monkeypatch: pytest.MonkeyPatch,
    has_outline: bool,
    mask_col: int,
    source_hit: bool,
    counted: bool,
) -> None:
    harness, grid, wkt = _overlap_case()
    mask = np.zeros((10, 10), dtype=bool)
    mask[2, mask_col] = True
    result = SimpleNamespace(
        flags=[],
        source_distance_m=120.0,
        reference_members=[],
        composite_amf_spread=0.0,
        emission=SimpleNamespace(q_kg_h=5000.0, q_sigma_kg_h=1000.0),
        delta_omega=np.full((10, 10), 0.2),
        grid=grid,
        plume=SimpleNamespace(mask=mask, source_hit=source_hit),
    )
    monkeypatch.setattr(harness, "analyze", lambda *_a, **_k: result)
    event = {
        "id": "x",
        "region": "r",
        "method": "mbmp",
        "bbox": [0.0, 0.0, 1.0, 1.0],
        "published_q_t_h": 6.0,
        "published_sigma_t_h": 1.0,
        "target_scene_id": "T",
        "source_lonlat": [0.5, 0.5],
    }
    outline = harness.parse_outline(wkt) if has_outline else None  # type: ignore[attr-defined]
    row = harness.run_event(event, outline=outline)  # type: ignore[attr-defined]
    assert row["excluded"] is not counted
    if counted:
        assert row["q_ours_t_h"] == 5.0
    else:
        assert row["q_ours_t_h"] is None  # its rate must not look like this source's rate
        assert row["q_off_plume_t_h"] == 5.0
        assert "not_detected" in row["exclusion_reason"]
