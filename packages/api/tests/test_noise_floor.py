"""Noise-floor loader + resolution (fix 1 + fix 9b), offline."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openearth_api.services.noise_floor import ReferenceMode, load_floor, resolve_floor

_FLOOR = {
    "version": 1,
    "sites": {
        "Korpezhe, Turkmenistan": {"floor_kg_h": 6300.0, "detect_rate": 0.8, "n_pairs": 5},
        "Basra oil fields, Iraq": {"floor_kg_h": None, "detect_rate": 0.0, "n_pairs": 5},
    },
    "global": {"floor_kg_h": 5000.0, "n_detected": 20},
}


@pytest.mark.parametrize(
    ("floor", "site", "expected"),
    [
        (_FLOOR, "Korpezhe, Turkmenistan", (6300.0, "site")),
        (_FLOOR, "Some Custom Site", (5000.0, "global")),
        (_FLOOR, None, (5000.0, "global")),
        # Nothing was detected there, so the site has no floor of its own.
        (_FLOOR, "Basra oil fields, Iraq", (5000.0, "global")),
        ({}, "Korpezhe, Turkmenistan", (None, None)),
    ],
)
def test_resolve_floor(floor: Any, site: str | None, expected: tuple[float | None, str]) -> None:
    assert resolve_floor(floor, site) == expected


def test_load_floor_reads_file_and_handles_absence(tmp_path: Path) -> None:
    path = tmp_path / "noise_floor_v1.json"
    path.write_text(json.dumps(_FLOOR))
    assert load_floor("single", path)["version"] == 1
    # A missing floor (not frozen yet) loads as empty context, never an error.
    assert load_floor("single", tmp_path / "missing.json") == {}


@pytest.mark.parametrize(("mode", "version"), [("single", 4), ("composite", 6)])
def test_packaged_floor_schema(mode: ReferenceMode, version: int) -> None:
    floor = load_floor(mode)  # packaged
    assert floor["version"] == version
    assert floor["detect_params"].get("reference_mode", "single") == mode
    assert set(floor["provenance"]) >= {"git_hash", "lut_version", "run_utc", "window"}
    assert "floor_kg_h" in floor["global"]
    for entry in floor["sites"].values():
        assert {"n_pairs", "detect_rate", "q_noise_kg_h", "floor_kg_h"} <= set(entry)


@pytest.mark.parametrize("mode", ["single", "composite"])
def test_packaged_floors_follow_from_their_own_runs(mode: ReferenceMode) -> None:
    floor = load_floor(mode)
    pooled: list[float] = []
    for site in floor["sites"].values():
        rates = [run["q_kg_h"] for run in site["pairs"] if run["q_kg_h"] is not None]
        assert site["n_pairs"] == len(site["pairs"])
        assert site["detect_rate"] == pytest.approx(len(rates) / len(site["pairs"]), abs=1e-3)
        if rates:
            assert site["floor_kg_h"] == pytest.approx(median(rates), abs=0.01)
        else:
            assert site["floor_kg_h"] is None
        pooled += rates
    assert floor["global"]["n_detected"] == len(pooled)
    assert floor["global"]["floor_kg_h"] == pytest.approx(median(pooled), abs=0.01)


def test_site_noise_floor_route(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from openearth_api.services import methane_sites as svc

    sites = client.get("/api/methane/sites").json()
    name, sid = sites[0]["name"], sites[0]["id"]
    monkeypatch.setattr(
        svc,
        "load_floor",
        lambda _mode: {
            "sites": {name: {"floor_kg_h": 6300.0, "detect_rate": 0.8, "n_pairs": 5}},
            "global": {"floor_kg_h": 5000.0},
        },
    )
    body = client.get(f"/api/methane/sites/{sid}/noise-floor").json()
    assert body["floor_kg_h"] == 6300.0
    assert body["floor_source"] == "site"
    assert body["detect_rate"] == 0.8
    assert body["n_pairs"] == 5


def test_site_noise_floor_route_global_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openearth_api.services import methane_sites as svc

    sid = client.get("/api/methane/sites").json()[0]["id"]
    monkeypatch.setattr(
        svc, "load_floor", lambda _mode: {"sites": {}, "global": {"floor_kg_h": 5000.0}}
    )
    body = client.get(f"/api/methane/sites/{sid}/noise-floor").json()
    assert body["floor_kg_h"] == 5000.0
    assert body["floor_source"] == "global"
    assert body["n_pairs"] is None


def test_the_site_floor_is_the_one_of_the_reference_a_run_will_use(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openearth_api.services import methane_sites as svc

    floors = {"single": 5000.0, "composite": 2000.0}
    monkeypatch.setattr(
        svc, "load_floor", lambda mode: {"sites": {}, "global": {"floor_kg_h": floors[mode]}}
    )
    sid = client.get("/api/methane/sites").json()[0]["id"]
    url = f"/api/methane/sites/{sid}/noise-floor"
    assert client.get(url).json()["floor_kg_h"] == 2000.0  # what an automatic run uses
    assert client.get(url, params={"reference_mode": "single"}).json()["floor_kg_h"] == 5000.0
