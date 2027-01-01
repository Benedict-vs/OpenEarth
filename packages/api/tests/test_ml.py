"""Stage 5 — ML scan API (ORT session + EE faked by name in services.ml)."""

from __future__ import annotations

import json
import time
import weakref
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from openearth.ee.pixels import grid_for
from openearth.geometry import BBox
from openearth.methane.channels import CHANNELS
from openearth.methane.retrieval import RetrievalChip
from openearth.methane.scenes import S2Scene, pick_reference
from openearth.methane.wind import WindSample
from openearth_api.deps import ensure_ee
from openearth_api.services import ml as svc_ml

if TYPE_CHECKING:
    from fastapi import FastAPI

    from openearth.settings import Settings


def _wait_succeeded(client: TestClient, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] == "succeeded":
            return body
        if body["status"] in {"failed", "cancelled", "interrupted"}:
            raise AssertionError(f"job ended {body['status']}: {body.get('error')}")
        time.sleep(0.01)
    raise AssertionError("job did not succeed")


def _scene(sid: str) -> S2Scene:
    return S2Scene(sid, datetime(2021, 7, 1, 7, 46, tzinfo=UTC), 5.0, 50, "Sentinel-2A", 30.0, 5.0)


def _chip(scene: S2Scene) -> RetrievalChip:
    g = grid_for(BBox(53.7, 38.2, 53.72, 38.22), 20)
    r12 = np.full((g.height, g.width), 0.2, np.float32)
    r11 = (1.02 * r12).astype(np.float32)
    bands = {"B11": r11, "B12": r12, "B4": r12, "B3": r12, "B2": r12}
    return RetrievalChip(scene=scene, grid=g, bands=bands)


class _FakeSession:
    """Emits logits with a positive blob so candidates_from_prob finds one plume."""

    def get_inputs(self) -> list[Any]:
        return [SimpleNamespace(name="input")]

    def run(self, _outputs: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        x = next(iter(feed.values()))  # (1, 5, H, W)
        logits = np.full((1, 1, x.shape[2], x.shape[3]), -6.0, np.float32)
        logits[0, 0, 4:16, 4:16] = 6.0
        return [logits]


def _fake_model() -> dict[str, Any]:
    return {
        "session": _FakeSession(),
        "manifest": {
            "model_version": "plume_unet_v1",
            "threshold": 0.5,
            "min_px": 5,
            "latency_ms_p50": 15.6,
        },
        "stats": SimpleNamespace(channels=CHANNELS),  # normalize reads .channels/.median/.mad
    }


def _wind() -> WindSample:
    return WindSample(
        when=datetime(2021, 7, 1, tzinfo=UTC),
        u_ms=3.0,
        v_ms=1.0,
        speed_ms=3.16,
        wind_to_deg=70.0,
        wind_from_deg=250.0,
        collection_id="fake",
    )


@pytest.fixture
def scan_ready(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides[ensure_ee] = lambda: None
    from openearth.methane.channels import ChannelStats

    stats = ChannelStats(CHANNELS, (0.0,) * 5, (1.0,) * 5)
    model = _fake_model()
    model["stats"] = stats
    monkeypatch.setattr(svc_ml, "load_model", lambda _s: model)
    monkeypatch.setattr(svc_ml, "list_scenes", lambda *a, **k: [_scene("A"), _scene("B")])
    monkeypatch.setattr(svc_ml, "pick_reference", lambda target, cands: _scene("REF"))
    monkeypatch.setattr(svc_ml, "fetch_chip", lambda scene, bbox, **k: _chip(scene))
    monkeypatch.setattr(svc_ml, "sample_wind_at", lambda *a, **k: _wind())


def test_ml_status_absent_when_no_model(client: TestClient) -> None:
    body = client.get("/api/methane/ml/status").json()
    assert body["model_loaded"] is False
    assert body["model_version"] is None


@pytest.mark.parametrize("manifest", ["{ truncated", "[]", '{"model_version": "v1"}'])
def test_ml_damaged_manifest_is_unavailable_not_an_error(
    client: TestClient, app: FastAPI, test_settings: Settings, manifest: str
) -> None:
    app.dependency_overrides[ensure_ee] = lambda: None
    models = test_settings.data_dir / "ml" / "models"
    models.mkdir(parents=True)
    (models / "plume_unet_v1.onnx").write_bytes(b"not a model")
    (models / "plume_unet_v1.json").write_text(manifest)

    status = client.get("/api/methane/ml/status")
    assert status.status_code == 200
    assert status.json()["model_loaded"] is False

    site_id = client.get("/api/methane/sites").json()[0]["id"]
    scan = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    assert scan.status_code == 503
    assert "unreadable" in scan.json()["detail"]


GOOD_MANIFEST: dict[str, Any] = {
    "model_version": "v1",
    "threshold": 0.5,
    "min_px": 5,
    "latency_ms_p50": 15.6,
    "channel_stats": {"channels": list(CHANNELS), "median": [0.0] * 5, "mad": [1.0] * 5},
}


@pytest.mark.parametrize(
    ("change", "loaded"),
    [
        ({}, True),
        ({"latency_ms_p50": None}, True),
        ({"latency_ms_p50": "fast"}, False),
        ({"threshold": None}, False),
        ({"min_px": "x"}, False),
        ({"channel_stats": GOOD_MANIFEST["channel_stats"] | {"mad": ["a"] * 5}}, False),
    ],
)
def test_ml_manifest_values_are_checked_when_loaded(
    client: TestClient,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
    loaded: bool,
) -> None:
    import onnxruntime

    monkeypatch.setattr(svc_ml, "_cache", {})
    monkeypatch.setattr(onnxruntime, "InferenceSession", lambda *_a, **_k: _FakeSession())
    models = test_settings.data_dir / "ml" / "models"
    models.mkdir(parents=True)
    (models / "plume_unet_v1.onnx").write_bytes(b"a model")
    (models / "plume_unet_v1.json").write_text(json.dumps(GOOD_MANIFEST | change))
    status = client.get("/api/methane/ml/status")
    assert status.status_code == 200
    assert status.json()["model_loaded"] is loaded


# A chip-sized sub-area — seeded site ROIs are browse-scale and exceed the 20 m limit.
SCAN_ROI = {"kind": "bbox", "west": 53.9, "south": 38.4, "east": 54.0, "north": 38.5}


def test_ml_scan_requires_installed_model(client: TestClient, app: FastAPI) -> None:
    app.dependency_overrides[ensure_ee] = lambda: None
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    assert resp.status_code == 503  # model file not installed in the test data_dir


def test_ml_scan_rejects_oversized_bbox_at_submit(client: TestClient, scan_ready: None) -> None:
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "start": "2021-07-01", "end": "2021-08-01"},
    )
    assert resp.status_code == 422
    assert "Refusing" in resp.json()["detail"]


def test_ml_scan_end_to_end(client: TestClient, scan_ready: None) -> None:
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    assert resp.status_code == 200
    job = _wait_succeeded(client, resp.json()["job_id"])
    det_ids = job["result"]["detection_ids"]
    assert len(det_ids) == 2  # both fake scenes produce a candidate

    # feed: ml-sourced rows with a score column + read-derived physics agreement
    feed = client.get("/api/methane/detections", params={"source": "ml"}).json()
    assert len(feed) == 2
    assert feed[0]["source"] == "ml"
    assert feed[0]["score"] is not None
    assert feed[0]["score"] > 0.5
    assert feed[0]["physics_agreement"] == "physics_not_run"  # no physics row yet

    # detail: parsed result carries model_version, disagreement, review caption
    detail = client.get(f"/api/methane/detections/{det_ids[0]}").json()
    result = detail["result"]
    assert result["model_version"] == "plume_unet_v1"
    # scan-time snapshot (historical) + the read-time-derived typed field agree here
    assert result["disagreement"] == "physics_not_run"  # no physics row for this site+scene
    assert detail["physics_agreement"] == "physics_not_run"
    assert result["review"].startswith("ML candidate")
    assert result["n_candidates"] >= 1
    # grid corners must be present so the detail overlay places on the map
    assert detail["overlay_bounds"] is not None
    assert len(detail["overlay_bounds"]) == 4

    # the ML overlay works because the npz carries xch4_ppb
    png = client.get(f"/api/methane/detections/{det_ids[0]}/overlay.png", params={"vmax": 200})
    assert png.status_code == 200
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_the_scan_compares_its_own_mark_with_physics(
    client: TestClient, app: FastAPI, scan_ready: None
) -> None:
    from sqlmodel import Session

    from openearth_api.models import Detection

    body: dict[str, Any] = {"roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"}
    body["site_id"] = client.get("/api/methane/sites").json()[0]["id"]

    def scan() -> dict[str, dict[str, Any]]:
        job = _wait_succeeded(
            client, client.post("/api/methane/ml/scan", json=body).json()["job_id"]
        )
        ids = job["result"]["detection_ids"]
        details = [client.get(f"/api/methane/detections/{i}").json() for i in ids]
        return {d["scene_id"]: d for d in details}

    # A physics run of scene A that marks what the model marked there.
    first = scan()["A"]
    with Session(app.state.db_engine) as session:
        row = session.get(Detection, first["id"])
        assert row is not None
        values = row.model_dump() | {"id": "physics", "source": "physics"}
        values["result_json"] = json.dumps({"flags": [], "plume": {"n_pixels": 9}})
        session.add(Detection(**values))
        session.commit()

    second = scan()
    assert {s: d["result"]["disagreement"] for s, d in second.items()} == {
        "A": "agree",
        "B": "physics_not_run",
    }


def test_serve_reference_pool_widens_window(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reference pool spans ±150 d at cloud 60 (training environment, fix 11);
    targets still come only from the requested window."""
    from datetime import date, timedelta

    calls: list[tuple[Any, Any, float]] = []

    def spy_list_scenes(bbox: Any, start: Any, end: Any, *, max_cloud: float = 80.0) -> list:
        calls.append((start, end, max_cloud))
        return [_scene("A"), _scene("B")]

    monkeypatch.setattr(svc_ml, "list_scenes", spy_list_scenes)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    _wait_succeeded(client, resp.json()["job_id"])

    assert len(calls) == 2  # targets, then reference pool
    (t_start, t_end, _), (r_start, r_end, r_cloud) = calls
    assert (t_start, t_end) == (date(2021, 7, 1), date(2021, 8, 1))  # targets = requested range
    assert r_start == date(2021, 7, 1) - timedelta(days=150)
    assert r_end == date(2021, 8, 1) + timedelta(days=150)
    assert r_cloud == 60.0


def test_ml_scan_one_bad_scene_keeps_the_other_hits(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def flaky_fetch(scene: S2Scene, bbox: Any, **_k: Any) -> RetrievalChip:
        if scene.scene_id == "B":
            raise RuntimeError("EE computePixels quota on scene B")
        return _chip(scene)

    monkeypatch.setattr(svc_ml, "fetch_chip", flaky_fetch)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    assert len(result["detection_ids"]) == 1  # scene A's hit is reported, not stranded
    assert result["failed_scenes"] == [
        {"scene_id": "B", "error": "EE computePixels quota on scene B"}
    ]


def test_ml_scan_frees_a_scene_before_fetching_the_next(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored hit must not keep its arrays (tens of MB) alive while the next one runs."""
    targets: list[weakref.ref[RetrievalChip]] = []
    alive_at_fetch: list[int] = []

    def tracked_fetch(scene: S2Scene, bbox: Any, **_k: Any) -> RetrievalChip:
        chip = _chip(scene)
        if scene.scene_id != "REF":
            alive_at_fetch.append(sum(ref() is not None for ref in targets))
            targets.append(weakref.ref(chip))
        return chip

    monkeypatch.setattr(svc_ml, "fetch_chip", tracked_fetch)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    assert len(result["detection_ids"]) == 2
    assert alive_at_fetch == [0, 0]


def test_ml_scan_reads_sentinel_2c_and_refuses_an_unknown_spacecraft_without_fetching_it(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []

    def fetch(scene: S2Scene, bbox: Any, **_k: Any) -> RetrievalChip:
        fetched.append(scene.scene_id)
        chip = _chip(scene)
        if scene.scene_id != "REF":
            chip.bands["B12"] = chip.bands["B12"].copy()
            chip.bands["B12"][4:16, 4:16] *= 0.98  # methane where the model marks
        return chip

    scenes = [replace(_scene(s), spacecraft=f"Sentinel-2{s}") for s in ("A", "C", "D")]
    monkeypatch.setattr(svc_ml, "list_scenes", lambda *a, **k: scenes)
    monkeypatch.setattr(svc_ml, "fetch_chip", fetch)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    assert len(result["detection_ids"]) == 2
    (failed,) = result["failed_scenes"]
    assert failed["scene_id"] == "D"
    assert "does not support yet" in failed["error"]
    assert fetched == ["A", "REF", "C", "REF"]
    rows = {}
    for det_id in result["detection_ids"]:
        row = client.get(f"/api/methane/detections/{det_id}").json()
        rows[row["result"]["spacecraft"]] = row
    assert set(rows) == {"Sentinel-2A", "Sentinel-2C"}
    assert {r["result"]["reference_spacecraft"] for r in rows.values()} == {"Sentinel-2A"}
    # The same signal is more gas for 2C, whose band sees methane 17 % weaker.
    ratio = rows["Sentinel-2C"]["q_kg_h"] / rows["Sentinel-2A"]["q_kg_h"]
    assert ratio == pytest.approx(1.2, abs=0.04)


def test_ml_scan_never_compares_a_sentinel_2a_scene_with_a_2c_day(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []

    def fetch(scene: S2Scene, bbox: Any, **_k: Any) -> RetrievalChip:
        fetched.append(scene.scene_id)
        return _chip(scene)

    target = _scene("A")
    nearby_2c = replace(_scene("C"), spacecraft="Sentinel-2C", time=target.time + timedelta(days=2))
    own_day = replace(_scene("REF"), time=target.time + timedelta(days=20))

    def list_scenes(*_a: Any, **kwargs: Any) -> list[S2Scene]:
        # Only the second search, for reference days, limits the cloud cover.
        return [target, nearby_2c, own_day] if "max_cloud" in kwargs else [target]

    monkeypatch.setattr(svc_ml, "list_scenes", list_scenes)
    monkeypatch.setattr(svc_ml, "pick_reference", pick_reference)
    monkeypatch.setattr(svc_ml, "fetch_chip", fetch)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    assert len(result["detection_ids"]) == 1
    assert fetched == ["A", "REF"]


def test_ml_scan_failed_hit_leaves_no_array_file(
    client: TestClient,
    scan_ready: None,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real, calls = svc_ml.mask_outline_geojson, []

    def second_fails(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("no outline")
        return real(*args)

    monkeypatch.setattr(svc_ml, "mask_outline_geojson", second_fails)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    (det_id,) = result["detection_ids"]
    files = [f.name for f in test_settings.data_dir.glob("detections/*")]
    assert files == [f"{det_id}.npz"]


def test_ml_scan_fails_when_every_scene_fails(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dead_fetch(*_a: Any, **_k: Any) -> RetrievalChip:
        raise RuntimeError("EE down")

    monkeypatch.setattr(svc_ml, "fetch_chip", dead_fetch)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"},
    )
    job_id = resp.json()["job_id"]
    deadline = time.monotonic() + 5
    while client.get(f"/api/jobs/{job_id}").json()["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "failed"


def test_ml_scan_scans_each_overpass_once(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def tiles(sid: str) -> S2Scene:
        return S2Scene(
            sid, datetime(2019, 2, 4, 7, 19, tzinfo=UTC), 0.0, 106, "Sentinel-2B", 30.0, 5.0
        )

    copies = [
        tiles("20190204T071109_20190204T071212_T40SBH"),
        tiles("20190204T071109_20190204T071212_T39SYC"),
    ]
    monkeypatch.setattr(svc_ml, "list_scenes", lambda *a, **k: copies)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/ml/scan",
        json={"site_id": site_id, "roi": SCAN_ROI, "start": "2019-02-01", "end": "2019-02-10"},
    )
    result = _wait_succeeded(client, resp.json()["job_id"])["result"]
    assert len(result["detection_ids"]) == 1


def test_ml_scan_wind_falls_back_over_open_water(
    client: TestClient, scan_ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ERA5-Land is masked at sea: an offshore scan needs the global ERA5 fallback."""
    fallbacks: list[Any] = []

    def wind(*a: Any, fallback_collection_id: str | None = None, **k: Any) -> Any:
        fallbacks.append(fallback_collection_id)
        return _wind()

    monkeypatch.setattr(svc_ml, "sample_wind_at", wind)
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    body = {"site_id": site_id, "roi": SCAN_ROI, "start": "2021-07-01", "end": "2021-08-01"}
    job_id = client.post("/api/methane/ml/scan", json=body).json()["job_id"]
    deadline = time.monotonic() + 5
    while client.get(f"/api/jobs/{job_id}").json()["status"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert set(fallbacks) == {"ECMWF/ERA5/HOURLY"}
