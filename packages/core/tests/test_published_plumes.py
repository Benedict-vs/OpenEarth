"""Published-plume test set validation (offline, zero Earth Engine).

Guards ``scripts/data/published_plumes_v1.json``: every truth value has a source
and locator, every run matches its scene, and the counts quoted in
docs/methane_methods.md §8.4 follow from the data.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from openearth.geometry import BBox

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "data" / "published_plumes_v1.json"

Scene = dict[str, Any]


@pytest.fixture(scope="module")
def data() -> dict[str, Any]:
    with open(_PATH, encoding="utf-8") as fh:
        loaded: dict[str, Any] = json.load(fh)
    assert loaded["version"] == 1
    return loaded


@pytest.fixture(scope="module")
def scenes(data: dict[str, Any]) -> list[Scene]:
    return data["scenes"]  # type: ignore[no-any-return]


def _at_source(scene: Scene, method: str, choice: str | None = None) -> bool:
    return any(
        r["mask_at_source"]
        for r in scene["runs"]
        if r["method"] == method and (choice is None or r["reference_choice"] == choice)
    )


def _published(scene: Scene) -> float:
    rate = scene["published"]["rate_t_h"]
    return -1.0 if rate is None else float(rate)


def test_scenes_are_unique_and_well_formed(data: dict[str, Any], scenes: list[Scene]) -> None:
    assert len(scenes) == 17
    assert len({s["id"] for s in scenes}) == len({s["target_scene_id"] for s in scenes}) == 17
    for s in scenes:
        site = data["sites"][s["site"]]
        west, south, east, north = s["bbox"]
        BBox(west, south, east, north)
        assert west < site["lon"] < east
        assert south < site["lat"] < north
        day = datetime.fromisoformat(s["time_utc"]).date()
        assert s["target_scene_id"].startswith(day.strftime("%Y%m%d"))
        assert s["id"].endswith(day.isoformat())


def test_every_truth_value_is_sourced(data: dict[str, Any], scenes: list[Scene]) -> None:
    for s in scenes:
        pub = s["published"]
        assert pub["source"] in data["sources"]
        assert pub["locator"]
        assert s["truth"] in data["truth_values"]
        if s["truth"] == "rate_published":
            assert pub["rate_t_h"] > 0
        elif s["truth"] == "control":
            assert not pub["rate_t_h"]
        else:
            assert pub["rate_t_h"] is None
        if "cross_check" in pub:
            check = pub["cross_check"]
            assert check["source"] in data["sources"]
            assert check["rate_t_h"] == pytest.approx(pub["rate_t_h"], rel=0.05)
    for source in data["sources"].values():
        assert source["doi"].startswith("10.")
        assert source["checked"]


def test_runs_are_consistent(data: dict[str, Any], scenes: list[Scene]) -> None:
    algo_7_landed = date(2026, 7, 21)
    assert data["pipeline"]["algo_version"] == 7
    for s in scenes:
        assert {r["method"] for r in s["runs"]} == {"mbmp", "mbsp"}
        for r in s["runs"]:
            assert date.fromisoformat(r["run_date"]) >= algo_7_landed
            is_mbmp = r["method"] == "mbmp"
            assert (r["reference_scene_id"] is not None) == is_mbmp
            assert (r["reference_choice"] in {"auto", "pinned"}) == is_mbmp
            assert r["reference_scene_id"] != s["target_scene_id"]
            has_mask = r["mask_px"] > 0
            assert (r["rate_t_h"] is not None) == has_mask
            assert (r["source_distance_m"] is not None) == has_mask
            assert ("no_plume" in r["flags"]) != has_mask
            assert r["mask_at_source"] == (has_mask and "source_not_in_mask" not in r["flags"])


def test_counts_quoted_in_methods_doc(scenes: list[Scene]) -> None:
    large = [s for s in scenes if _published(s) >= 20]
    small = [s for s in scenes if 0 < _published(s) < 10]
    unrated = [s for s in scenes if s["truth"] == "active_no_rate"]
    controls = [s for s in scenes if s["truth"] == "control"]
    assert [len(g) for g in (large, small, unrated, controls)] == [4, 6, 3, 4]

    assert sum(_at_source(s, "mbmp", "auto") for s in large) == 4
    assert sum(_at_source(s, "mbsp") for s in large) == 3
    ratios = [
        r["rate_t_h"] / _published(s)
        for s in large
        for r in s["runs"]
        if r["reference_choice"] == "auto"
    ]
    assert (round(min(ratios), 2), round(max(ratios), 2)) == (0.47, 1.55)
    assert sum(_at_source(s, "mbmp") for s in small) == 2
    assert sum(_at_source(s, "mbmp") for s in unrated) == 3
    assert not any(_at_source(s, m) for s in controls for m in ("mbmp", "mbsp"))
    for method, reporting in (("mbmp", 3), ("mbsp", 4)):
        rated = [r for s in controls for r in s["runs"] if r["method"] == method and r["rate_t_h"]]
        assert len(rated) == reporting
