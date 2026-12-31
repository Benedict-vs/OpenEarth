"""Noise-floor loader + resolution (fix 1 + fix 9b), offline."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from openearth_api.models import Detection, utcnow_iso
from openearth_api.services.noise_floor import ReferenceMode, load_floor, resolve_floor

if TYPE_CHECKING:
    from fastapi import FastAPI

_FLOOR = {
    "version": 1,
    "sites": {
        "Korpezhe, Turkmenistan": {"floor_kg_h": 6300.0, "detect_rate": 0.8, "n_pairs": 5},
        "Basra oil fields, Iraq": {"floor_kg_h": None, "detect_rate": 0.0, "n_pairs": 5},
    },
    "global": {"floor_kg_h": 5000.0, "n_detected": 20},
}


def test_resolve_floor_prefers_site() -> None:
    floor, source, below = resolve_floor(_FLOOR, "Korpezhe, Turkmenistan", 4000.0)
    assert floor == 6300.0
    assert source == "site"
    assert below is True  # 4000 ≤ 6300


def test_resolve_floor_above_site_floor_not_below() -> None:
    _, _, below = resolve_floor(_FLOOR, "Korpezhe, Turkmenistan", 9000.0)
    assert below is False  # 9000 > 6300


def test_resolve_floor_unknown_site_uses_global() -> None:
    floor, source, below = resolve_floor(_FLOOR, "Some Custom Site", 4000.0)
    assert floor == 5000.0
    assert source == "global"
    assert below is True


def test_resolve_floor_none_site_uses_global() -> None:
    _, source, _ = resolve_floor(_FLOOR, None, 6000.0)
    assert source == "global"


def test_resolve_floor_site_with_null_floor_falls_back_to_global() -> None:
    # Basra detected nothing (floor_kg_h None) → the pooled global floor.
    floor, source, _ = resolve_floor(_FLOOR, "Basra oil fields, Iraq", 100.0)
    assert floor == 5000.0
    assert source == "global"


def test_resolve_floor_no_data_is_empty_context() -> None:
    floor, source, below = resolve_floor({}, "Korpezhe, Turkmenistan", 4000.0)
    assert floor is None
    assert source is None
    assert below is False


def test_resolve_floor_needs_q_to_flag_below() -> None:
    _, _, below = resolve_floor(_FLOOR, "Korpezhe, Turkmenistan", None)
    assert below is False


def test_load_floor_reads_file_and_handles_absence(tmp_path: Path) -> None:
    path = tmp_path / "noise_floor_v1.json"
    path.write_text(json.dumps(_FLOOR))
    assert load_floor("single", path)["version"] == 1
    # A missing floor (not frozen yet) loads as empty context, never an error.
    assert load_floor("single", tmp_path / "missing.json") == {}


@pytest.mark.parametrize(("mode", "version"), [("single", 4), ("composite", 5)])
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


def test_a_detection_is_read_against_the_floor_of_its_own_reference(
    client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openearth_api.services import methane_detections, methane_sites

    floors = {"single": 5000.0, "composite": 2000.0}
    for svc in (methane_detections, methane_sites):
        monkeypatch.setattr(
            svc, "load_floor", lambda mode: {"sites": {}, "global": {"floor_kg_h": floors[mode]}}
        )
    # The last row is from before reports said which reference they used.
    results = {"a": {"reference_mode": "composite"}, "b": {"reference_mode": "single"}, "c": {}}
    now = utcnow_iso()
    for det_id, result in results.items():
        row = Detection(
            id=det_id,
            site_id=None,
            source="physics",
            status="candidate",
            method="mbmp",
            scene_id="S",
            scene_time_utc="2023-06-16T07:00:00+00:00",
            q_kg_h=3000.0,
            params_json="{}",
            result_json=json.dumps(result),
            array_path="x.npz",
            created_at=now,
            updated_at=now,
        )
        with Session(app.state.db_engine) as session:
            session.add(row)
            session.commit()

    feed = {d["id"]: d for d in client.get("/api/methane/detections").json()}
    for det_id, floor in {"a": 2000.0, "b": 5000.0, "c": 5000.0}.items():
        detail = client.get(f"/api/methane/detections/{det_id}").json()
        for out in (feed[det_id], detail):
            assert out["noise_floor_kg_h"] == floor
            assert out["below_noise_floor"] is (floor > 3000.0)

    sid = client.get("/api/methane/sites").json()[0]["id"]
    url = f"/api/methane/sites/{sid}/noise-floor"
    assert client.get(url).json()["floor_kg_h"] == 2000.0  # what an automatic run uses
    assert client.get(url, params={"reference_mode": "single"}).json()["floor_kg_h"] == 5000.0
