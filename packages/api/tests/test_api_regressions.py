"""Regressions from the 2026-12 bug sweep (offline; Earth Engine faked)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session

from openearth.settings import Settings
from openearth_api.app import create_app
from openearth_api.deps import ensure_ee
from openearth_api.models import Render, utcnow_iso
from openearth_api.schemas import ThumbnailRequest
from openearth_api.services import export as export_service
from openearth_api.services import inspect as inspect_service
from openearth_api.services import thumbnails as thumbs
from openearth_api.services import tiles as tiles_service

ROI = {"kind": "bbox", "west": 8.58, "south": 49.35, "east": 8.77, "north": 49.46}
PRE = {"start": "2023-06-01", "end": "2023-07-01"}
POST = {"start": "2024-06-01", "end": "2024-07-01"}
DNBR = {"dataset": "s2", "product": "DNBR", "roi": ROI, "dates": POST}
CH4 = {
    "dataset": "s2",
    "product": "CH4_ANOMALY",
    "roi": ROI,
    "composite": "date_window",
    "target_date": "2024-06-15",
    "methane_ref": PRE,
}


@pytest.fixture
def seams(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app.dependency_overrides[ensure_ee] = lambda: None
    calls: dict[str, Any] = {}

    def compare(key: str, roi: Any, rs: date, re_: date, s: date, e: date, source: str) -> str:
        calls["compare"] = (str(rs), str(re_), str(s), str(e))
        return "compare-image"

    def anomaly(roi: Any, target: date, half: int, rs: date, re_: date) -> str:
        calls["anomaly"] = (str(target), str(rs), str(re_))
        return "anomaly-image"

    def export(image: Any, spec: Any, roi: Any, scale: int, dest: Path, **kw: Any) -> Path:
        calls["export"] = image
        dest.write_bytes(b"II*\x00")
        return dest

    monkeypatch.setattr(tiles_service, "get_compare_image", compare)
    monkeypatch.setattr(tiles_service, "build_methane_anomaly_composite", anomaly)
    monkeypatch.setattr(export_service, "export_geotiff", export)
    monkeypatch.setattr(inspect_service, "sample_point", lambda image, *a: 0.25)
    return calls


# ── reference windows reach export and inspect ──


def test_compare_product_can_be_inspected(client: TestClient, seams: dict[str, Any]) -> None:
    resp = client.post("/api/inspect", json={**DNBR, "ref": PRE, "lon": 8.7, "lat": 49.4})
    assert resp.status_code == 200, resp.text
    assert resp.json()["value"] == 0.25
    assert seams["compare"] == ("2023-06-01", "2023-07-01", "2024-06-01", "2024-07-01")


def test_compare_product_can_be_exported(client: TestClient, seams: dict[str, Any]) -> None:
    resp = client.post("/api/export/geotiff", json={**DNBR, "ref": PRE})
    assert resp.status_code == 200, resp.text
    assert "compare" in seams


def test_methane_quicklook_can_be_inspected_and_exported(
    client: TestClient, seams: dict[str, Any]
) -> None:
    resp = client.post("/api/inspect", json={**CH4, "lon": 8.7, "lat": 49.4})
    assert resp.status_code == 200, resp.text
    assert client.post("/api/export/geotiff", json=CH4).status_code == 200
    assert seams["anomaly"] == ("2024-06-15", "2023-06-01", "2023-07-01")


def test_builder_product_without_reference_is_still_refused(
    client: TestClient, seams: dict[str, Any]
) -> None:
    bare = {k: v for k, v in CH4.items() if k != "methane_ref"}
    assert client.post("/api/export/geotiff", json=bare).status_code == 422
    assert client.post("/api/inspect", json={**bare, "lon": 8.7, "lat": 49.4}).status_code == 422


# ── two-window products on single-window routes: 422 at submit ──


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/api/scenes", {}),
        ("/api/timeseries", {}),
        ("/api/timelapse", {"step": {"mode": "interval", "interval_days": 10}}),
        ("/api/timelapse/preflight", {"step": {"mode": "interval", "interval_days": 10}}),
    ],
)
def test_compare_product_refused_where_it_cannot_run(
    client: TestClient, seams: dict[str, Any], path: str, extra: dict[str, Any]
) -> None:
    resp = client.post(path, json={**DNBR, **extra})
    assert resp.status_code == 422, resp.text
    assert "reference" in resp.json()["detail"]


# ── thumbnail cache lifetime ──


def test_methane_quicklook_thumbnail_expires_while_the_window_is_open() -> None:
    today = date.today()
    req = ThumbnailRequest.model_validate({**CH4, "target_date": today.isoformat()})
    assert thumbs._effective_end_date(req) is not None
    # composite='mean' is the schema default; the builder ignores it and reads target_date.
    req = ThumbnailRequest.model_validate(
        {**CH4, "composite": "mean", "target_date": today.isoformat()}
    )
    end = thumbs._effective_end_date(req)
    assert end is not None
    assert end >= today


# ── timelapse: orphaned renders + preflight ──


def _add_running_render(engine: Any, render_id: str) -> None:
    now = utcnow_iso()
    with Session(engine) as session:
        session.add(
            Render(
                id=render_id,
                title="t",
                dataset="s5p",
                product="NO2",
                params_json="{}",
                roi_json=json.dumps(ROI),
                status="running",
                fps=6,
                format="mp4",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def test_restart_releases_renders_left_running(app: FastAPI, test_settings: Settings) -> None:
    with TestClient(app):
        _add_running_render(app.state.db_engine, "orphan")
    with TestClient(create_app(settings=test_settings)) as client:
        assert client.get("/api/timelapse").json()[0]["status"] == "failed"
        assert client.delete("/api/timelapse/orphan").status_code == 204


class _Coll:
    def __init__(self, n: int) -> None:
        self.n = n

    def size(self) -> _Coll:
        return self

    def getInfo(self) -> int:
        return self.n


def _preflight(client: TestClient) -> dict[str, Any]:
    body = {
        "dataset": "s2",
        "product": "RGB",
        "roi": ROI,
        "dates": {"start": "2024-06-01", "end": "2024-06-03"},
        "step": {"mode": "interval", "interval_days": 1},
    }
    resp = client.post("/api/timelapse/preflight", json=body)
    assert resp.status_code == 200, resp.text
    out: dict[str, Any] = resp.json()
    return out


def test_preflight_counts_the_last_day_of_each_window(
    client: TestClient, seams: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import openearth.providers as providers

    monkeypatch.setattr(
        providers, "get_collection", lambda product, roi, s, e, src: _Coll((e - s).days)
    )
    assert [w["scene_count"] for w in _preflight(client)["windows"]] == [1, 1, 1]


def test_preflight_does_not_cache_an_earth_engine_outage(
    client: TestClient, seams: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import openearth.providers as providers

    def down(*a: Any) -> _Coll:
        raise RuntimeError("quota")

    monkeypatch.setattr(providers, "get_collection", down)
    assert _preflight(client)["empty_count"] == 3
    monkeypatch.setattr(providers, "get_collection", lambda *a: _Coll(4))
    assert _preflight(client)["empty_count"] == 0
