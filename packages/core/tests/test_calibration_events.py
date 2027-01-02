"""Stage 1a — calibration event set validation (offline, zero Earth Engine).

Guards the committed ``scripts/data/calibration_events.json`` against the
curation criteria in docs/phase3.5-execution-plan.md: same-scene S2 events with
provenance, N ≥ 10, per-site cap, region diversity, valid bboxes. Since version 2 the
file holds two groups: 17 events with a pinned box and reference, and drawn ones without.
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openearth.geometry import BBox
from openearth.methane import conversion
from openearth.methane.ime import McParams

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
    assert data["version"] == 2
    return data["events"]  # type: ignore[no-any-return]


def _pinned(events: list[dict[str, object]]) -> list[dict[str, object]]:
    return [e for e in events if "bbox" in e]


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
    assert len(_pinned(events)) == 17
    assert all(e["method"] in _METHODS for e in _pinned(events))


def test_drawn_events_follow_the_draw(events: list[dict[str, object]]) -> None:
    drawn = [e for e in events if "bbox" not in e]
    assert len(drawn) > 100
    for e in drawn:
        assert float(e["published_q_t_h"]) >= 5.0  # type: ignore[arg-type]
        assert float(e["published_wind_ms"]) > 0  # type: ignore[arg-type]
        assert e["source_lonlat"] == [e["lon"], e["lat"]]
        # the Lab picks method, box and reference itself; a stored one would be ignored
        assert not {"method", "reference_scene_id"} & set(e)
        # the image is the one UNEP measured: same day
        assert str(e["target_scene_id"])[:8] == str(e["published_time_utc"])[:10].replace("-", "")
    targets = [(e["target_scene_id"], *e["source_lonlat"]) for e in events]  # type: ignore[misc]
    assert len(targets) == len(set(targets))


def test_bboxes_construct_valid(events: list[dict[str, object]]) -> None:
    for e in _pinned(events):
        west, south, east, north = e["bbox"]  # type: ignore[misc]
        bbox = BBox(west=west, south=south, east=east, north=north)
        # source must fall inside the analysis bbox
        lon, lat = e["lon"], e["lat"]
        assert bbox.west <= lon <= bbox.east  # type: ignore[operator]
        assert bbox.south <= lat <= bbox.north  # type: ignore[operator]


def test_mbsp_rows_have_source_lonlat(events: list[dict[str, object]]) -> None:
    for e in _pinned(events):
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
    for e in _pinned(events):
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


def _fake_result(grid: object, mask: np.ndarray, **other: object) -> SimpleNamespace:
    """What ``run_event`` reads of a DetectionResult: 5 ± 1 t/h from *mask*."""
    values: dict[str, object] = {
        "flags": [],
        "source_distance_m": 120.0,
        "reference": None,
        "reference_mode": "single",
        "wind": SimpleNamespace(speed_ms=3.0),
        "reference_members": [],
        "composite_amf_spread": 0.0,
        "emission": SimpleNamespace(q_kg_h=5000.0, q_sigma_kg_h=1000.0),
        "delta_omega": np.full(mask.shape, 0.2),
        "grid": grid,
        "plume": SimpleNamespace(mask=mask, n_pixels=int(mask.sum()), source_hit=True),
    }
    return SimpleNamespace(**(values | other))


_EVENT: dict[str, object] = {
    "id": "x",
    "region": "r",
    "source_ref": "UNEP-IMEO (id_plume=aa-11, id_source=bb-22)",
    "method": "mbsp",
    "bbox": [0.0, 0.0, 1.0, 1.0],
    "reference_scene_id": "R",
    "published_q_t_h": 6.0,
    "published_sigma_t_h": 1.0,
    "target_scene_id": "T",
    "source_lonlat": [0.5, 0.5],
    "published_wind_ms": 6.0,
}


@pytest.mark.parametrize("config", ["lab", "pinned"])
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
    config: str,
) -> None:
    harness, grid, wkt = _overlap_case()
    mask = np.zeros((10, 10), dtype=bool)
    mask[2, mask_col] = True
    result = _fake_result(
        grid,
        mask,
        flags=["blind_ground"],
        plume=SimpleNamespace(mask=mask, n_pixels=1, source_hit=source_hit),
    )
    calls: list[tuple[object, dict[str, object]]] = []
    monkeypatch.setattr(harness, "analyze", lambda box, _t, **k: calls.append((box, k)) or result)
    outline = harness.parse_outline(wkt) if has_outline else None  # type: ignore[attr-defined]
    row = harness.run_event(_EVENT, outline=outline, config=config)  # type: ignore[attr-defined]
    ((box, kwargs),) = calls
    # Everything else is the detector's default, which is the Lab's.
    assert set(kwargs) == {"reference_mode", "reference_scene_id", "method", "source_lonlat", "mc"}
    assert kwargs["source_lonlat"] == (0.5, 0.5)
    assert kwargs["mc"] == McParams(n=500, seed=0)
    assert (row["source"], row["flags"]) == ("bb-22", ["blind_ground"])
    if config == "lab":  # what a user gets, whatever the event file pins
        assert (kwargs["reference_mode"], kwargs["reference_scene_id"]) == ("composite", None)
        assert kwargs["method"] == "mbmp"
        assert box == harness.lab_box(0.5, 0.5)  # type: ignore[attr-defined]
    else:
        assert (kwargs["reference_mode"], kwargs["reference_scene_id"]) == ("single", "R")
        assert kwargs["method"] == "mbsp"
        assert box == BBox(0.0, 0.0, 1.0, 1.0)
    assert row["excluded"] is not counted
    if counted:
        assert (row["q_ours_t_h"], row["sigma_ours_t_h"]) == (5.0, 1.0)
        # U_eff = 0.33 U10 + 0.45: 2.43 m/s with the published wind, 1.44 m/s with ours
        assert row["q_with_published_wind_t_h"] == pytest.approx(5.0 * 2.43 / 1.44, abs=1e-3)
    else:
        assert row["q_ours_t_h"] is None  # its rate must not look like this source's rate
        assert row["q_off_plume_t_h"] == 5.0
        assert "not_detected" in row["exclusion_reason"]


@pytest.mark.parametrize(
    ("n_out", "column", "counted"),
    [(2, 3.0, True), (3, 3.0, False), (3, 2.9, True)],  # of ten pixels; more than 20 % is too many
)
def test_a_mask_outside_the_range_of_the_conversion_does_not_count(
    monkeypatch: pytest.MonkeyPatch, n_out: int, column: float, counted: bool
) -> None:
    harness, grid, _wkt = _overlap_case()
    mask = np.zeros((10, 10), dtype=bool)
    mask[2] = True
    delta_omega = np.full((10, 10), 0.2)
    delta_omega[2, :n_out] = column
    result = _fake_result(grid, mask, delta_omega=delta_omega)
    monkeypatch.setattr(harness, "analyze", lambda *_a, **_k: result)
    row = harness.run_event(_EVENT)  # type: ignore[attr-defined]
    assert row["excluded"] is not counted
    if not counted:
        assert row["q_ours_t_h"] is None
        assert row["q_out_of_range_t_h"] == 5.0
        assert "inversion_validity" in row["exclusion_reason"]


def test_a_mask_that_only_touches_the_outline_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    harness, grid, wkt = _overlap_case()
    mask = np.zeros((10, 10), dtype=bool)
    mask[2, 5:10] = True  # one of five pixels inside
    monkeypatch.setattr(harness, "analyze", lambda *_a, **_k: _fake_result(grid, mask))
    outline = harness.parse_outline(wkt)  # type: ignore[attr-defined]
    row = harness.run_event(_EVENT, outline=outline)  # type: ignore[attr-defined]
    assert (row["excluded"], row["mask_in_outline"]) == (False, 0.2)


def test_no_plume_and_a_failed_analysis_are_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    harness, grid, _wkt = _overlap_case()
    result = _fake_result(grid, np.zeros((10, 10), dtype=bool), flags=["no_plume"])
    monkeypatch.setattr(harness, "analyze", lambda *_a, **_k: result)
    none = harness.run_event(_EVENT)  # type: ignore[attr-defined]
    monkeypatch.setattr(harness, "analyze", lambda *_a, **_k: {}["B12"])
    broken = harness.run_event(_EVENT)  # type: ignore[attr-defined]
    assert (none["excluded"], none["exclusion_reason"]) == (True, "no_plume")
    assert harness._failed([none, broken]) == ["x: analyze failed: 'B12'"]  # type: ignore[attr-defined]


# ── The harness itself ──


def _row(ours: float | None, published: float, source: str = "s") -> dict[str, object]:
    return {
        "id": f"{source}-{published}",
        "source": source,
        "published_q_t_h": published,
        "published_sigma_t_h": 1.0,
        "q_ours_t_h": ours,
        "sigma_ours_t_h": 1.0,
        "excluded": ours is None,
        "reference_members": ["A", "B"],
    }


def test_lab_box_is_ten_kilometres_around_the_source() -> None:
    box = _load_harness().lab_box(54.0, 38.5)
    assert (box.west + box.east) / 2 == pytest.approx(54.0)
    assert (box.north - box.south) * 111.32 == pytest.approx(10.0)
    width = (box.east - box.west) * 111.32 * math.cos(math.radians(38.5))
    assert width == pytest.approx(10.0)
    # the harness must measure what the Lab shows, so the two defaults go together
    web = (_REPO_ROOT / "apps/web/src/lib/analysisArea.ts").read_text(encoding="utf-8")
    assert "DEFAULT_ANALYSIS_KM = 10" in web


def test_rate_classes_count_misses_and_sort_three_ways() -> None:
    harness = _load_harness()
    rows = [_row(4.0, 6.0), _row(None, 7.0), _row(30.0, 7.5), _row(10.0, 25.0)]
    classes = harness.rate_classes(rows)
    first = classes["published"][0]
    assert (first["from_t_h"], first["to_t_h"]) == (5.0, 8.0)
    assert (first["n_found"], first["n_events"]) == (2, 3)
    assert first["median_ratio"] == pytest.approx((4 / 6 + 4) / 2)
    assert classes["published"][-1]["to_t_h"] is None  # JSON has no infinity
    assert classes["ours"][-1]["median_ratio"] == pytest.approx(4.0)
    assert sum(c["n_found"] for c in classes["geometric_mean"]) == 2  # sqrt(24) is below 5
    limit = harness.rate_classes([_row(8.0, 8.0)])["published"]  # a limit opens its class
    assert [c["n_found"] for c in limit] == [c["n_events"] for c in limit] == [0, 1, 0, 0]


def test_summary_keeps_kinds_of_truth_apart_and_weak_rates_out() -> None:
    rows = [_row(q, 10.0, f"s{i}") | {"group": "satellite"} for i, q in enumerate((8.0, 9.0, 10.0))]
    rows += [_row(30.0, 10.0, "m1") | {"group": "metered"}, _row(90.0, 1.4) | {"group": "metered"}]
    result = _load_harness().summary(rows)
    assert result["aggregates"]["n_quantified"] == 4  # not the release of 1.4 t/h
    assert result["groups"]["satellite"]["median_ratio"] == pytest.approx(0.9)
    assert result["groups"]["metered"] == {"n_quantified": 1}
    assert "groups" not in _load_harness().summary([_row(5.0, 6.0)])


_INDEPENDENT_PATH = _REPO_ROOT / "scripts" / "data" / "independent_events.json"


def test_independent_events_are_well_formed(events: list[dict[str, object]]) -> None:
    data = json.loads(_INDEPENDENT_PATH.read_text(encoding="utf-8"))
    rows = data["events"]
    assert len({e["id"] for e in rows}) == len(rows)
    groups = {"other_satellite", "paper", "metered_release"}
    assert {e["group"] for e in rows} == groups
    for e in rows:
        assert re.fullmatch(r"\d{8}T\d{6}_\d{8}T\d{6}_T\d{2}[A-Z]{3}", e["target_scene_id"])
        assert e["site"]
        assert e["source_ref"]
        assert "bbox" not in e
        if e["group"] == "other_satellite":
            assert e["published_instrument"] in {"EMIT", "EnMAP", "PRISMA"}
            assert e["published_q_t_h"] >= 5.0
            assert e["hours_apart"] <= 3.0
            assert e["source"] == "unep_eye_on_methane"
    # the licence covers UNEP's part, in this file too
    assert data["third_party_license"]["license"] == "CC-BY-NC-SA-4.0"
    assert "unep_eye_on_methane" in data["third_party_license"]["applies_to"]


def test_cache_answers_the_second_call_from_disk(tmp_path: Path) -> None:
    harness = _load_harness()
    cache = harness.EarthEngineCache(tmp_path)
    cache._ready = True  # no Earth Engine here
    calls: list[str] = []
    scene = SimpleNamespace(scene_id="S1", cloud=1)
    fetch = cache._cached("fetch_chip", lambda s, *, scale_m: calls.append(s.scene_id) or [1, 2])
    assert fetch(scene, scale_m=20) == fetch(scene, scale_m=20) == [1, 2]
    assert (calls, cache.downloaded) == (["S1"], 1)
    fetch(scene, scale_m=10)  # another question, another answer
    assert len(calls) == 2
    offline = harness.EarthEngineCache(tmp_path, offline=True)
    again = offline._cached("fetch_chip", lambda *_a, **_k: pytest.fail("went online"))
    assert again(scene, scale_m=20) == [1, 2]
    with pytest.raises(harness.CacheMissError, match="not in the cache"):
        again(SimpleNamespace(scene_id="S2"), scale_m=20)


def test_events_of_a_single_source_get_no_interval() -> None:
    rows = [_row(q, 6.0, "a") for q in (5.0, 6.0, 7.0)]
    values = _load_harness().summary(rows)["aggregates"]
    assert (values["n_sources"], values["median_ratio"]) == (1, 1.0)
    assert not [key for key in values if key.endswith(("_ci95", "_without_one_source"))]


def test_cache_keeps_every_question_of_the_detector_apart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _load_harness()
    asked: list[tuple[object, ...]] = []
    for name in ("list_scenes", "fetch_chip", "sample_wind_at"):
        monkeypatch.setattr(harness.detect, name, lambda *a, _n=name: asked.append((_n, *a)) or 1)
    cache = harness.EarthEngineCache(tmp_path)
    cache._ready = True
    cache.install()
    scene, box, other = SimpleNamespace(scene_id="S"), BBox(0, 0, 1, 1), BBox(0, 0, 1, 2)
    for _ in range(2):
        harness.detect.fetch_chip(scene, box)
        harness.detect.fetch_chip(scene, other)
        harness.detect.list_scenes(box, "2020-01-01", "2020-02-01")
        harness.detect.list_scenes(box, "2020-01-01", "2020-03-01")
        harness.detect.sample_wind_at(box, "07:00")
        harness.detect.sample_wind_at(box, "08:00")
        harness.detect.sample_wind_at(scene, box)  # the arguments of another question
    assert len(asked) == len(set(map(repr, asked))) == 7


def test_a_damaged_answer_is_fetched_again_or_stops_an_offline_run(tmp_path: Path) -> None:
    harness = _load_harness()
    cache = harness.EarthEngineCache(tmp_path)
    cache._ready = True
    fetch = cache._cached("fetch_chip", lambda _scene: "pixels")
    fetch("S1")
    (file,) = tmp_path.glob("*.pkl.z")
    file.write_bytes(file.read_bytes()[:-4])
    offline = harness.EarthEngineCache(tmp_path, offline=True)
    with pytest.raises(harness.CacheMissError):
        offline._cached("fetch_chip", lambda _scene: pytest.fail("went online"))("S1")
    assert offline.missed == 1
    assert fetch("S1") == "pixels"
    assert cache.downloaded == 2
    assert harness._read_answer(file) == "pixels"


def test_a_cache_made_with_other_fetch_settings_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _load_harness()
    harness.EarthEngineCache(tmp_path)
    harness.EarthEngineCache(tmp_path)  # the same settings: fine
    monkeypatch.setattr(harness, "CHIP_BANDS", (*harness.CHIP_BANDS, "B9"))
    with pytest.raises(RuntimeError, match="other fetching code"):
        harness.EarthEngineCache(tmp_path)


def test_outlines_are_not_downloaded_offline_and_none_may_be_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _load_harness()
    table = tmp_path / "plumes.csv"
    monkeypatch.setattr(harness, "_OUTLINES_PATH", table)
    monkeypatch.setattr(harness.urllib.request, "urlretrieve", lambda *_a: pytest.fail("online"))
    with pytest.raises(harness.CacheMissError, match="outlines"):
        harness.load_outlines([_EVENT], offline=True)
    wkt = "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 0)))"
    table.write_text(f'id_plume,geometry\naa-11,"{wkt}"\n', encoding="utf-8")
    assert set(harness.load_outlines([_EVENT], offline=True)) == {"x"}
    with pytest.raises(RuntimeError, match="no published outline"):
        harness.load_outlines([_EVENT, _EVENT | {"id": "y", "source_ref": "id_plume=cc-33"}])


@pytest.mark.parametrize("swallowed", [False, True])
def test_an_offline_run_stops_at_a_gap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, swallowed: bool
) -> None:
    harness = _load_harness()
    for name in harness.EarthEngineCache.NAMES:  # install() replaces them; restore afterwards
        monkeypatch.setattr(harness.detect, name, getattr(harness.detect, name))

    def analyze(*_args: object, **_kwargs: object) -> None:
        try:
            harness.detect.fetch_chip(SimpleNamespace(scene_id="never fetched"), None)
        except Exception:
            if not swallowed:  # analyze itself goes on without a wind, for example
                raise
        raise ValueError("another reason")

    monkeypatch.setattr(harness, "analyze", analyze)
    monkeypatch.setattr(harness, "_CACHE_DIR", tmp_path / "cache")
    path = tmp_path / "events.json"
    event = {"id": "x", "region": "r", "site": "s", "source_ref": "doi", "target_scene_id": "T"}
    event |= {"published_q_t_h": 6.0, "published_sigma_t_h": 1.0, "source_lonlat": [0.5, 0.5]}
    path.write_text(json.dumps({"events": [event]}), encoding="utf-8")
    with pytest.raises(harness.CacheMissError, match="without --offline"):
        harness.run_harness(events_path=path, offline=True)


def test_recuration_leaves_events_without_a_box_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _REPO_ROOT / "scripts" / "curate_calibration_events.py"
    spec = importlib.util.spec_from_file_location("curate_calibration_events", path)
    assert spec is not None
    assert spec.loader is not None
    curate = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, curate)
    spec.loader.exec_module(curate)
    monkeypatch.setattr(curate, "initialize", lambda: None)
    monkeypatch.setattr(curate, "resolve_method", lambda e, _lut: {"id": e["id"], "method": "x"})
    assert len(curate.recurate(str(_EVENTS_PATH))) == 17


def test_a_baseline_is_never_overwritten(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = _load_harness()
    monkeypatch.setattr(harness, "run_harness", lambda *_a, **_k: pytest.fail("ran"))
    monkeypatch.setattr(sys, "argv", ["calibration_harness.py", "--freeze-as", "5.4"])
    assert harness.main() == 1
    assert "append-only" in capsys.readouterr().out


def _run(rows: list[dict[str, object]], **other: object) -> dict[str, object]:
    return {"events": rows, "config": "lab", **_load_harness().summary(rows), **other}


def _event_lines(lines: list[str]) -> list[str]:
    return [line.strip() for line in lines if re.match(r"\s+\w-\d", line)]


def test_compare_names_every_changed_event() -> None:
    names = "abcdefg"
    old = [_row(5.0, 6.0, name) for name in names]
    new = [_row(5.0, 6.0, name) for name in names[:-1]] + [_row(5.0, 6.0, "h")]
    new[1] |= {"q_ours_t_h": 5.5}
    new[2] |= {"reference_members": ["A", "C"]}
    new[3] |= {"q_ours_t_h": None, "excluded": True, "exclusion_reason": "no_plume"}
    new[4] |= {"sigma_ours_t_h": 2.0, "flags": ["surface_change"]}
    for row in old:
        row |= {"flags": [], "exclusion_reason": None}
    old[5] |= {"q_ours_t_h": None, "excluded": True, "exclusion_reason": "no_plume"}
    for row in (new[0], new[1], new[2], new[3], new[5]):
        row["flags"] = []
    assert _event_lines(_load_harness().compare(_run(old), _run(new))) == [
        "b-6.0: 5.0 t/h → 5.5 t/h",
        "c-6.0: other reference days",
        "d-6.0: 5.0 t/h → not counted; exclusion_reason None → no_plume",
        "e-6.0: sigma_ours_t_h 1.0 → 2.0; flags [] → ['surface_change']",
        "f-6.0: not counted → 5.0 t/h; exclusion_reason no_plume → None",
        "h-6.0: not in the baseline",
        "g-6.0: only in the baseline",
    ]


def test_compare_says_when_the_runs_are_of_different_kinds_or_too_small() -> None:
    harness = _load_harness()
    rows = [_row(5.0, 6.0, name) for name in "abc"]
    lines = harness.compare(_run(rows), _run(rows[:2], config="pinned"))
    assert lines[0] == "  config: lab in the baseline, pinned now"
    assert sum("too few events" in line for line in lines) == 4


def _main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict[str, object]], *args: str
) -> tuple[int, list[tuple[object, ...]], list[str]]:
    """``main`` with *args* over a run that gives *rows*: exit code, calls, files written."""
    harness = _load_harness()
    calls: list[tuple[object, ...]] = []

    def run_harness(config: str, *, events_path: Path, offline: bool) -> dict[str, object]:
        calls.append((config, events_path, offline))
        provenance = dict.fromkeys(("lut_version", "algo_version", "mc_seed", "mc_n", "git_hash"))
        return _run(rows, **provenance)

    monkeypatch.setattr(harness, "run_harness", run_harness)
    monkeypatch.setattr(harness, "_REPO_ROOT", tmp_path)
    (tmp_path / "scripts" / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "argv", ["calibration_harness.py", *args])
    code = harness.main()
    return code, calls, [f.name for f in (tmp_path / "scripts" / "data").iterdir()]


_GOOD = {"exclusion_reason": None, "flags": []}


def test_main_runs_the_lab_settings_unless_told_otherwise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [_row(5.0, 6.0, name) | _GOOD for name in "abc"]
    assert _main(monkeypatch, tmp_path, rows) == (0, [("lab", _EVENTS_PATH, False)], [])
    other = ["--config", "pinned", "--offline", "--events", "other.json"]
    _code, calls, _files = _main(monkeypatch, tmp_path, rows, *other)
    assert calls == [("pinned", Path("other.json"), True)]


@pytest.mark.parametrize(
    ("n_good", "n_failed", "written"), [(10, 0, True), (9, 0, False), (10, 1, False)]
)
def test_a_baseline_needs_enough_events_and_no_failed_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, n_good: int, n_failed: int, written: bool
) -> None:
    rows = [_row(5.0, 6.0, f"s{i}") | _GOOD for i in range(n_good)]
    broken = {"exclusion_reason": "analyze failed: no answer", "flags": []}
    rows += [_row(None, 6.0, "f") | broken] * n_failed
    code, _calls, files = _main(monkeypatch, tmp_path, rows, "--freeze-as", "9.9")
    assert (code == 0) is written
    assert files == (["calibration_baseline_v9.9.json"] if written else [])


def test_a_comparison_with_a_failed_event_ends_with_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [_row(5.0, 6.0, f"s{i}") | _GOOD for i in range(10)]
    _main(monkeypatch, tmp_path, rows, "--freeze-as", "9.9")
    assert _main(monkeypatch, tmp_path, rows, "--compare", "9.9")[0] == 0
    rows[3] |= {"q_ours_t_h": None, "excluded": True, "exclusion_reason": "analyze failed: gone"}
    assert _main(monkeypatch, tmp_path, rows, "--compare", "9.9")[0] == 1
    assert "1 events could not be analysed" in capsys.readouterr().out


def test_the_pinned_configuration_runs_the_events_that_have_a_box(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _load_harness()
    monkeypatch.setattr(harness.EarthEngineCache, "install", lambda _self: None)
    monkeypatch.setattr(harness, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(harness, "load_outlines", lambda _events, *, offline: {})
    monkeypatch.setattr(harness, "run_event", lambda e, **_k: _row(5.0, 6.0) | {"id": e["id"]})
    assert len(harness.run_harness("pinned")["events"]) == 17
    assert len(harness.run_harness("lab")["events"]) == 140


@pytest.mark.parametrize(
    ("version", "events_path"),
    [
        ("5.5", _EVENTS_PATH),
        ("5.5-independent", _INDEPENDENT_PATH),
        ("6", _EVENTS_PATH),
        ("6.1", _EVENTS_PATH),
        ("6.1-independent", _INDEPENDENT_PATH),
    ],
)
def test_lab_baseline_follows_from_its_rows(version: str, events_path: Path) -> None:
    baseline = json.loads(
        (_REPO_ROOT / "scripts" / "data" / f"calibration_baseline_v{version}.json").read_text()
    )
    events = json.loads(events_path.read_text(encoding="utf-8"))["events"]
    assert (baseline["config"], baseline["events_file"]) == ("lab", events_path.name)
    assert [r["id"] for r in baseline["events"]] == [e["id"] for e in events]
    for row, event in zip(baseline["events"], events, strict=True):
        assert row["published_q_t_h"] == event["published_q_t_h"]
        assert row["excluded"] is (row["q_ours_t_h"] is None)
        assert bool(row["exclusion_reason"]) is row["excluded"]
    again = json.loads(json.dumps(_load_harness().summary(baseline["events"])))
    assert again["rate_classes"] == baseline["rate_classes"]
    frozen = {"all": baseline["aggregates"], **baseline.get("groups", {})}
    computed = {"all": again["aggregates"], **again.get("groups", {})}
    assert computed.keys() == frozen.keys()
    for name, values in computed.items():
        for key, value in values.items():
            assert value == pytest.approx(frozen[name][key]), (name, key)
