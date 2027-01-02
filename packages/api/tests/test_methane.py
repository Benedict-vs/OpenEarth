"""Stage 8 — methane sites/scenes/analyze/detections API (EE faked by name)."""

from __future__ import annotations

import dataclasses
import io
import json
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from openearth.methane.rate_range import RateRange
from openearth.settings import Settings
from openearth_api.db import _MIGRATIONS, create_db_engine, migrate
from openearth_api.deps import ensure_ee
from openearth_api.services import methane_analyze as svc_analyze
from openearth_api.services import methane_detections as svc_detections
from openearth_api.services import methane_sites as svc_sites

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

KORPEZHE = {"kind": "bbox", "west": 53.7, "south": 38.2, "east": 54.7, "north": 38.8}
# A chip-sized sub-area of the site — the full site bbox exceeds the 20 m limit.
KORPEZHE_SUB = {"kind": "bbox", "west": 53.9, "south": 38.4, "east": 54.0, "north": 38.5}


def _wait_status(client: TestClient, job_id: str, status: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] == status:
            return
        if body["status"] in {"failed", "cancelled", "interrupted"} and status == "succeeded":
            raise AssertionError(f"job ended {body['status']}: {body.get('error')}")
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not reach {status}")


# ── migration 3 ──


def _table_names(engine: Any) -> set[str]:
    from sqlalchemy import inspect as sa_inspect

    return set(sa_inspect(engine).get_table_names())


def test_migration3_on_fresh_db(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "fresh.db")
    assert migrate(engine) == len(_MIGRATIONS)
    assert {"sites", "detections", "reference_events"} <= _table_names(engine)


def test_migration3_on_v2_db(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "v2.db")
    # Bring the DB up to exactly version 2, then let migrate() apply the rest.
    with engine.begin() as conn:
        for batch in _MIGRATIONS[:2]:
            for stmt in batch:
                conn.exec_driver_sql(stmt)
        conn.exec_driver_sql("PRAGMA user_version = 2")
    assert migrate(engine) == len(_MIGRATIONS)
    assert {"sites", "detections", "reference_events"} <= _table_names(engine)


# ── seeding ──


def test_sites_seeded_once(client: TestClient) -> None:
    sites = client.get("/api/methane/sites").json()
    assert len(sites) == 7
    assert all(not s["name"].startswith("CH4: ") for s in sites)


def test_seed_sites_idempotent(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "seed.db")
    migrate(engine)
    svc_sites.seed_sites(engine)
    svc_sites.seed_sites(engine)  # second boot must not duplicate
    assert len(svc_sites.list_sites(engine)) == 7


# ── sites CRUD + 409 ──


def test_sites_crud_and_duplicate_conflict(client: TestClient) -> None:
    body = {"name": "Test Site", "bbox": KORPEZHE, "notes": "hi"}
    created = client.post("/api/methane/sites", json=body)
    assert created.status_code == 201
    site_id = created.json()["id"]

    dup = client.post("/api/methane/sites", json=body)
    assert dup.status_code == 409

    patched = client.patch(f"/api/methane/sites/{site_id}", json={"notes": "updated"})
    assert patched.status_code == 200
    assert patched.json()["notes"] == "updated"

    assert client.delete(f"/api/methane/sites/{site_id}").status_code == 204
    assert client.patch(f"/api/methane/sites/{site_id}", json={"notes": "x"}).status_code == 404


# ── scenes route ──


def _fake_scene(scene_id: str, cloud: float) -> Any:
    from openearth.methane.scenes import S2Scene

    return S2Scene(
        scene_id=scene_id,
        time=datetime(2018, 6, 19, 7, 46, tzinfo=UTC),
        cloud_pct=cloud,
        relative_orbit=50,
        spacecraft="Sentinel-2A",
        sun_zenith_deg=40.0,
        view_zenith_deg=5.0,
    )


def test_scenes_route(client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides[ensure_ee] = lambda: None
    monkeypatch.setattr(
        svc_sites,
        "list_scenes",
        lambda *a, **k: [_fake_scene("s_clear", 5.0), _fake_scene("s_cloud", 60.0)],
    )
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.get(
        f"/api/methane/sites/{site_id}/scenes",
        params={"start": "2018-06-01", "end": "2018-07-01"},
    )
    assert resp.status_code == 200
    scenes = resp.json()
    assert [s["scene_id"] for s in scenes] == ["s_clear", "s_cloud"]
    assert scenes[0]["ref_ok"] is True  # cloud 5 ≤ 30
    assert scenes[1]["ref_ok"] is False  # cloud 60
    # amf = 1/cos(40°) + 1/cos(5°)
    assert scenes[0]["amf"] == pytest.approx(2.3092, abs=1e-3)


# ── analyze flow (canned DetectionResult) ──


def _canned_result(with_plume: bool = True) -> Any:
    from openearth.ee.pixels import GridSpec
    from openearth.methane.detect import DetectionResult
    from openearth.methane.ime import EmissionEstimate
    from openearth.methane.plume import PlumeMask
    from openearth.methane.wind import WindSample

    shape = (12, 12)
    grid = GridSpec(x0=53.9, y0=38.5, xscale=1e-4, yscale=1e-4, width=12, height=12)
    mask = np.zeros(shape, dtype=bool)
    if with_plume:
        mask[4:8, 4:8] = True
    xch4 = np.zeros(shape, dtype=np.float64)
    xch4[mask] = 120.0
    plume = PlumeMask(
        mask=mask, sigma=1.0, k_sigma=2.0, n_pixels=int(mask.sum()), area_m2=float(mask.sum() * 400)
    )
    emission = EmissionEstimate(
        q_kg_h=8000.0 if with_plume else float("nan"),
        q_sigma_kg_h=2000.0 if with_plume else float("nan"),
        percentiles={"p05": 5000.0, "p25": 6500.0, "p50": 8000.0, "p75": 9500.0, "p95": 11000.0},
        histogram={"edges": [0.0, 1.0], "counts": [1.0]},
        ime_kg=1000.0,
        l_m=80.0,
        u_eff_ms=1.77,
        u10_ms=4.0,
        sigma_u10_ms=1.5,
        wind_from_deg=270.0,
        n_mc=500,
    )
    scene = _fake_scene("20180619T074619_x", 5.0)
    return DetectionResult(
        target=scene,
        reference=None,
        method="mbsp",
        grid=grid,
        delta_r=np.zeros(shape),
        delta_omega=np.zeros(shape),
        xch4_ppb=xch4,
        rgb=np.full((*shape, 3), 0.2, dtype=np.float32),
        plume=plume,
        emission=emission,
        wind=WindSample.from_uv(scene.time, 4.0, 0.0, "test"),
        calibration={"c_target": 1.02, "c_ref": float("nan"), "n_excluded_target": 3.0},
        flags=[] if with_plume else ["no_plume"],
        clip_fractions={"target_lo": 0.0, "target_hi": 0.0, "ref_lo": 0.0, "ref_hi": 0.0},
    )


@pytest.fixture
def analyze_ready(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides[ensure_ee] = lambda: None
    result = _canned_result(with_plume=True)
    at_source = dataclasses.replace(result.plume, source_hit=True)
    result = dataclasses.replace(
        result,
        plume=at_source,
        source_score=6.0,
        rate_range=RateRange(1900.0, 3100.0, 9200.0, 13000.0),
    )
    monkeypatch.setattr(svc_analyze, "analyze", lambda *a, **k: result)


def test_analyze_flow_end_to_end(client: TestClient, analyze_ready: None) -> None:
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/analyze",
        json={
            "site_id": site_id,
            "roi": KORPEZHE_SUB,
            "target_scene_id": "20180619T074619_x",
            "method": "mbsp",
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    _wait_status(client, job_id, "succeeded")

    det_id = client.get(f"/api/jobs/{job_id}").json()["result"]["detection_id"]

    # Feed row — the roi analysis area must not break the site linkage
    feed = client.get("/api/methane/detections", params={"site_id": site_id}).json()
    assert len(feed) == 1
    assert feed[0]["id"] == det_id
    assert feed[0]["site_id"] == site_id
    assert feed[0]["q_kg_h"] == pytest.approx(8000.0)
    assert feed[0]["status"] == "candidate"
    expected = {"p05_kg_h": 1900, "p16_kg_h": 3100, "p84_kg_h": 9200, "p95_kg_h": 13000}
    assert feed[0]["rate_range"] == expected

    # Detail
    detail = client.get(f"/api/methane/detections/{det_id}").json()
    assert detail["method"] == "mbsp"
    assert detail["rate_range"] == detail["result"]["rate_range"] == expected
    assert detail["ime_kg"] == pytest.approx(1000.0)
    assert detail["mask_geojson"]["type"] == "FeatureCollection"
    assert detail["overlay_bounds"][0] == [pytest.approx(53.9), pytest.approx(38.5)]
    assert detail["result"]["calibration"]["c_ref"] is None  # NaN → null

    # Overlay PNG honors vmin/vmax
    png = client.get(f"/api/methane/detections/{det_id}/overlay.png", params={"vmax": 200})
    assert png.status_code == 200
    assert png.headers["content-type"] == "image/png"
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"

    # Array download
    npz = client.get(f"/api/methane/detections/{det_id}/array.npz")
    assert npz.status_code == 200
    # The file goes on without the row, so it says itself what its outline was drawn on.
    with np.load(io.BytesIO(npz.content)) as arrays:
        stored = json.loads(str(arrays["params"]))
    assert stored["mask_domain"] == detail["params"]["mask_domain"] == "source_signal"

    # PATCH status/notes
    patched = client.patch(
        f"/api/methane/detections/{det_id}", json={"status": "accepted", "notes": "looks real"}
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "accepted"
    assert patched.json()["notes"] == "looks real"

    # DELETE removes row + npz
    assert client.delete(f"/api/methane/detections/{det_id}").status_code == 204
    assert client.get(f"/api/methane/detections/{det_id}").status_code == 404


@pytest.mark.parametrize(
    ("changes", "orbit", "tile"),
    [
        ({}, False, False),
        ({"relative_orbit": 7}, True, False),
        ({"scene_id": "20180609T074619_20180609T075534_T40RUN"}, False, True),
        ({"scene_id": "20180609T074619_x"}, False, False),  # its tile is not known
        (None, False, False),  # MBSP has no reference
    ],
)
def test_a_result_says_where_its_reference_comes_from(
    changes: dict[str, Any] | None, orbit: bool, tile: bool
) -> None:
    result = _canned_result()
    target = dataclasses.replace(result.target, scene_id="20180619T074619_20180619T075534_T39RUN")
    reference = None
    if changes is not None:
        same_place = {"scene_id": "20180609T074619_20180609T075534_T39RUN"}
        reference = dataclasses.replace(target, **{**same_place, **changes})
    result = dataclasses.replace(result, target=target, reference=reference, flare_distance_m=212.5)
    payload = svc_analyze._result_payload(result, 120.0)
    assert (payload["reference_other_orbit"], payload["reference_other_tile"]) == (orbit, tile)
    assert payload["flare_distance_m"] == 212.5


@pytest.mark.parametrize(
    ("score", "at_source", "domain"),
    [
        (5.2, True, "source_signal"),
        (1.1, False, "frozen_lut_delta_omega"),  # no plume at the source, a mark elsewhere
        (None, True, "frozen_lut_delta_omega"),  # the source test could not be asked
    ],
)
def test_a_result_says_which_signal_its_outline_was_drawn_on(
    score: float | None, at_source: bool, domain: str
) -> None:
    canned = _canned_result()
    plume = dataclasses.replace(canned.plume, source_hit=at_source)
    result = dataclasses.replace(canned, plume=plume, source_score=score)
    payload = svc_analyze._result_payload(result, 120.0)
    assert (payload["source_score"], payload["mask_domain"]) == (score, domain)


def test_a_rate_without_a_source_has_no_range_of_its_own() -> None:
    assert svc_analyze._result_payload(_canned_result(), 120.0)["rate_range"] is None


def test_a_result_names_the_satellites_of_both_images() -> None:
    result = _canned_result()
    reference = dataclasses.replace(result.target, spacecraft="Sentinel-2C")
    payload = svc_analyze._result_payload(dataclasses.replace(result, reference=reference), 120.0)
    assert payload["spacecraft"] == "Sentinel-2A"
    assert payload["reference_spacecraft"] == "Sentinel-2C"
    alone = svc_analyze._result_payload(dataclasses.replace(result, reference=None), 120.0)
    assert alone["reference_spacecraft"] is None


def test_analyze_requires_site_or_roi(client: TestClient, analyze_ready: None) -> None:
    resp = client.post("/api/methane/analyze", json={"target_scene_id": "x"})
    assert resp.status_code == 422  # neither site_id nor roi


def test_analyze_composite_with_explicit_reference_is_422(
    client: TestClient, analyze_ready: None
) -> None:
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/analyze",
        json={
            "site_id": site_id,
            "roi": KORPEZHE_SUB,
            "target_scene_id": "20180619T074619_x",
            "reference_scene_id": "20180609T074619_x",
            "reference_mode": "composite",  # contradiction → 422
        },
    )
    assert resp.status_code == 422


def test_the_automatic_reference_is_the_composite_unless_a_scene_is_given() -> None:
    from openearth_api.schemas import AnalyzeRequest

    assert AnalyzeRequest(target_scene_id="T").reference_mode == "composite"
    pinned = AnalyzeRequest(target_scene_id="T", reference_scene_id="R")
    assert pinned.reference_mode == "single"
    assert pinned.model_dump()["reference_mode"] == "single"  # what the detection row stores
    assert AnalyzeRequest(target_scene_id="T", method="mbsp").reference_mode == "single"
    with pytest.raises(ValueError, match="cannot be combined"):
        AnalyzeRequest(target_scene_id="T", reference_scene_id="R", reference_mode="composite")


def test_analyze_rejects_oversized_bbox_at_submit(client: TestClient, analyze_ready: None) -> None:
    # Seeded site ROIs are browse-scale (~100 km); without a chip-sized roi the
    # submit must 422 immediately instead of failing minutes into the job.
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    resp = client.post(
        "/api/methane/analyze",
        json={"site_id": site_id, "target_scene_id": "20180619T074619_x"},
    )
    assert resp.status_code == 422
    assert "Refusing" in resp.json()["detail"]


# ── tiles methane_ref quicklook ──


def test_tiles_methane_ref_unlocks_anomaly(
    client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openearth_api.services import tiles as tiles_svc

    app.dependency_overrides[ensure_ee] = lambda: None
    called = {"anomaly": False}

    def fake_anomaly(*_a: Any, **_k: Any) -> Any:
        called["anomaly"] = True
        return object()  # a stand-in ee.Image; mint is faked below

    monkeypatch.setattr(tiles_svc, "build_methane_anomaly_composite", fake_anomaly)
    monkeypatch.setattr(
        tiles_svc,
        "mint_tile_url",
        lambda *a, **k: type(
            "R",
            (),
            {
                "url": "https://x/{z}/{x}/{y}",
                "expires_at": datetime(2030, 1, 1, tzinfo=UTC),
                "attribution": "ESA",
            },
        )(),
    )

    body = {
        "dataset": "s2",
        "product": "CH4_ANOMALY",
        "roi": KORPEZHE,
        "composite": "date_window",
        "target_date": "2018-06-19",
        "methane_ref": {"start": "2018-05-01", "end": "2018-06-01"},
    }
    resp = client.post("/api/tiles", json=body)
    assert resp.status_code == 200, resp.text
    assert called["anomaly"] is True

    # Without methane_ref it still 422s.
    del body["methane_ref"]
    assert client.post("/api/tiles", json=body).status_code == 422


# ── Screening job (Stage 9) ──


def test_screening_job(client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    from openearth.methane.tropomi import Hotspot
    from openearth_api.services import methane_screening as svc_screening

    app.dependency_overrides[ensure_ee] = lambda: None
    monkeypatch.setattr(
        svc_screening,
        "screen_region",
        lambda *a, **k: [Hotspot(38.5, 53.9, 40.0, 55.0, 4.2, 3, 3)],
    )
    resp = client.post(
        "/api/methane/screening",
        json={"roi": KORPEZHE, "start": "2023-06-01", "end": "2023-07-01"},
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    _wait_status(client, job_id, "succeeded")
    result = client.get(f"/api/jobs/{job_id}").json()["result"]
    assert result["hotspots"][0]["mean_enh_ppb"] == pytest.approx(40.0)
    assert result["hotspots"][0]["weeks_flagged"] == 3


# ── Validation (Stage 9) ──


def test_validation_import_and_cross_match(client: TestClient, analyze_ready: None) -> None:
    # Import a small CSV of reference events (one near the Korpezhe detection).
    csv = (
        b"lat,lon,date,rate\n"
        b"38.5,53.9,2018-06-19,11.2\n"  # coincident in space+time
        b"0.0,0.0,2000-01-01,1.0\n"  # far away
    )
    imp = client.post(
        "/api/methane/validation/import",
        files={"file": ("events.csv", csv, "text/csv")},
        data={"source": "imeo", "fmt": "csv"},
    )
    assert imp.status_code == 200
    # `rate` is unit-agnostic + default unit="auto" → rates dropped (never guessed),
    # but the events still import and cross-match on space + time.
    assert imp.json() == {"imported": 2, "skipped": 0, "duplicates": 0, "rates_dropped": 2}

    events = client.get("/api/methane/validation/events").json()
    assert len(events) == 2

    # Run an analysis to get a detection near (38.5, 53.9), then validate it.
    site_id = client.get("/api/methane/sites").json()[0]["id"]
    job = client.post(
        "/api/methane/analyze",
        json={
            "site_id": site_id,
            "roi": KORPEZHE_SUB,
            "target_scene_id": "20180619T074619_x",
            "method": "mbsp",
        },
    ).json()
    _wait_status(client, job["job_id"], "succeeded")
    det_id = client.get(f"/api/jobs/{job['job_id']}").json()["result"]["detection_id"]

    verdict = client.post(f"/api/methane/detections/{det_id}/validate").json()
    assert verdict["verdict"] == "confirmed"
    assert len(verdict["matched_event_ids"]) == 1

    # The verdict is persisted on the detection detail.
    detail = client.get(f"/api/methane/detections/{det_id}").json()
    assert detail["validation"]["verdict"] == "confirmed"


def test_validation_import_counts_skipped(client: TestClient) -> None:
    csv = b"lat,lon,date,rate\n38.5,53.9,2018-06-19,10\n,53.9,2018-06-19,10\n"
    imp = client.post(
        "/api/methane/validation/import",
        files={"file": ("e.csv", csv, "text/csv")},
        data={"source": "manual", "fmt": "csv"},
    )
    assert imp.json() == {"imported": 1, "skipped": 1, "duplicates": 0, "rates_dropped": 1}


def test_validation_import_of_null_features_is_empty_not_an_error(client: TestClient) -> None:
    imp = client.post(
        "/api/methane/validation/import",
        files={"file": ("e.geojson", b'{"features": null}', "application/geo+json")},
        data={"source": "manual", "fmt": "geojson"},
    )
    assert imp.status_code == 200
    assert imp.json() == {"imported": 0, "skipped": 0, "duplicates": 0, "rates_dropped": 0}


def test_validation_import_unit_field_and_imeo_kg_h(client: TestClient) -> None:
    """The `unit` form field scales agnostic columns; IMEO kg/h passes through."""
    # Unit-declared IMEO kg/h column → stored verbatim, nothing dropped.
    imeo = client.post(
        "/api/methane/validation/import",
        files={
            "file": (
                "imeo.csv",
                b"lat,lon,tile_date,ch4_fluxrate\n38.5,53.9,2019-11-20,1620.4\n",
                "text/csv",
            )
        },
        data={"source": "imeo", "fmt": "csv"},
    )
    assert imeo.json() == {"imported": 1, "skipped": 0, "duplicates": 0, "rates_dropped": 0}
    stored = client.get("/api/methane/validation/events").json()
    assert stored[-1]["q_kg_h"] == pytest.approx(1620.4)

    # Unit-agnostic `rate` with an explicit unit=t_h → scaled, nothing dropped.
    th = client.post(
        "/api/methane/validation/import",
        files={"file": ("r.csv", b"lat,lon,date,rate\n10,10,2020-01-01,5.0\n", "text/csv")},
        data={"source": "x", "fmt": "csv", "unit": "t_h"},
    )
    assert th.json() == {"imported": 1, "skipped": 0, "duplicates": 0, "rates_dropped": 0}

    # A > 500 t/h rate is a unit error → dropped by the guard.
    guard = client.post(
        "/api/methane/validation/import",
        files={
            "file": ("g.csv", b"lat,lon,date,source_rate_t_h\n11,11,2020-01-01,999\n", "text/csv")
        },
        data={"source": "x", "fmt": "csv"},
    )
    assert guard.json() == {"imported": 1, "skipped": 0, "duplicates": 0, "rates_dropped": 1}


def test_validation_import_dedupes_and_survives_bad_files(client: TestClient) -> None:
    def post(name: str, body: bytes, fmt: str, source: str = "dup") -> Any:
        return client.post(
            "/api/methane/validation/import",
            files={"file": (name, body, "text/plain")},
            data={"source": source, "fmt": fmt},
        )

    row = b"lat,lon,date\n20,20,2021-03-01\n"
    assert post("a.csv", row, "csv").json()["imported"] == 1
    again = post("a.csv", row, "csv").json()  # re-import must not duplicate
    assert (again["imported"], again["duplicates"]) == (0, 1)
    # Same event from another source is a distinct record.
    assert post("a.csv", row, "csv", source="other").json()["imported"] == 1

    # Unplaceable coordinates are skipped, never stored as NULL/inf.
    bad = post(
        "b.csv", b"lat,lon,date\nnan,1,2021-03-01\n999,1,2021-03-01\ninf,1,2021-03-01\n", "csv"
    )
    assert bad.status_code == 200
    assert (bad.json()["imported"], bad.json()["skipped"]) == (0, 3)

    # Malformed files → 422 or a counted skip, never a 500.
    assert post("c.csv", b"\xff\xfe\x00bad", "csv").status_code == 422
    assert post("d.json", b"{not json", "geojson").status_code == 422
    nulls = post(
        "e.json",
        b'{"features": [null, {"geometry": {"type": "Point", "coordinates": [1]}}]}',
        "geojson",
    )
    assert nulls.status_code == 200
    assert (nulls.json()["imported"], nulls.json()["skipped"]) == (0, 2)
    polygon = (
        b'{"features": [{"geometry": {"type": "Polygon", "coordinates": []}, "properties": {}}]}'
    )
    assert post("f.json", polygon, "geojson").json()["skipped"] == 1  # counted, not invisible


# ── fix 8: read-time ML↔physics agreement derivation ──


def _square(west: float, south: float = 38.0, size: float = 0.01) -> str:
    east, north = west + size, south + size
    ring = [[west, north], [east, north], [east, south], [west, south], [west, north]]
    geometry = {"type": "MultiPolygon", "coordinates": [[ring]]}
    feature = {"type": "Feature", "geometry": geometry, "properties": {}}
    return json.dumps({"type": "FeatureCollection", "features": [feature]})


def _seed_physics(engine: Any, scene_id: str, *, outline: str | None, run: int = 0) -> None:
    from sqlmodel import Session

    row = _detection_row(f"phys_{scene_id}_{run}", 1)
    row.scene_id = scene_id
    row.mask_geojson = outline
    result = {"flags": [], "plume": {"n_pixels": 42}}
    if outline is None:
        result = {"flags": ["no_plume"], "plume": {"n_pixels": 0}}
    row.result_json = json.dumps(result)
    with Session(engine) as session:
        session.add(row)
        session.commit()


def test_physics_agrees_only_where_it_marks_the_same_ground(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "agree.db")
    migrate(engine)
    _seed_physics(engine, "PLUME", outline=_square(54.0))
    _seed_physics(engine, "EMPTY", outline=None)
    # Several runs of one scene: one that marks the spot is enough, wherever it stands.
    for run, outline in enumerate([None, _square(54.02), _square(54.0), None]):
        _seed_physics(engine, "RUNS", outline=outline, run=run)

    def state(scene_id: str, ml_west: float, site_id: int = 1) -> str:
        outline = _square(ml_west)
        return svc_detections.derive_physics_agreement(engine, site_id, scene_id, outline)

    assert state("PLUME", 54.005) == "agree"
    # A mark somewhere else that day used to count as agreement.
    assert state("PLUME", 54.02) == "physics_elsewhere"
    assert state("EMPTY", 54.0) == "physics_no_plume"
    assert state("RUNS", 54.0) == state("RUNS", 54.02) == "agree"
    assert state("RUNS", 54.04) == "physics_elsewhere"
    assert state("ABSENT", 54.0) == "physics_not_run"
    assert state("PLUME", 54.0, site_id=2) == "physics_not_run"  # another site's run

    # The feed compares every ML row with its own outline.
    from sqlmodel import Session

    with Session(engine) as session:
        for name, west in (("same", 54.0), ("other", 54.02)):
            row = _detection_row(name, 1)
            row.source, row.scene_id, row.mask_geojson = "ml", "PLUME", _square(west)
            session.add(row)
        session.commit()
    feed = svc_detections.list_detections(engine, None, None, "ml", limit=10, offset=0)
    states = {d.id: d.physics_agreement for d in feed}
    assert states == {"same": "agree", "other": "physics_elsewhere"}
    assert svc_detections.get_detection_detail(engine, "same").physics_agreement == "agree"


def test_a_flag_the_app_no_longer_shows_is_dropped_from_stored_runs(tmp_path: Path) -> None:
    from sqlmodel import Session

    engine = create_db_engine(tmp_path / "retired.db")
    migrate(engine)
    row = _detection_row("old", None)
    # Every flag that is still raised.
    kept = [
        "source_not_in_mask",
        "incomplete_reference",
        "reference_mismatch",
        "surface_change",
        "surface_correlated",
        "lut_hi_clipped_mask",
        "net_negative_ime",
        "no_plume",
        "blind_ground",
        "sparse_chip",
        "source_outside_chip",
        "no_reference_mbsp_fallback",
        "wind_fallback_used",
        "composite_reference_unavailable",
        "composite_amf_spread",
    ]
    retired = [
        "possible_plume",
        "clipped_inversion",
        "cloudy_chip",
        "cross_tile_reference",
        "different_orbit_reference",
        "flare_lit_reference",
        "flare_lit_target",
        "nan_in_mask",
        "not_b12_dimming",
        "source_linked_mask",
        "unstable_mask",
        "possible_reference_contamination",
    ]
    row.result_json = json.dumps({"flags": [*kept[:3], *retired, *kept[3:]], "l_m": 1.0})
    with Session(engine) as session:
        session.add(row)
        session.commit()

    detail = svc_detections.get_detection_detail(engine, "old")
    assert detail.flags == kept
    # Nor in the raw result beside it, but what they said about the reference is still a fact.
    facts = {"reference_other_orbit": True, "reference_other_tile": True}
    assert detail.result == {"flags": kept, "l_m": 1.0, **facts}
    feed = svc_detections.list_detections(engine, None, None, None, limit=10, offset=0)
    assert [d.flags for d in feed] == [kept]


@pytest.mark.parametrize(
    ("params", "result", "other_flags", "shown"),
    [
        ({}, {"surface_change": 0.02}, [], True),
        ({"source_lonlat": None}, {"surface_change": None}, [], True),
        ({"source_lonlat": [54.0, 38.0]}, {"surface_change": 0.02}, [], False),
        # The source was not used, so the mark was asked about.
        ({"source_lonlat": [54.0, 38.0]}, {"surface_change": 0.02}, ["source_outside_chip"], True),
        ({}, {"surface_change": None}, ["no_plume"], False),  # no mark to say it about
        ({}, {}, [], False),  # before ALGO 8 a blob anywhere raised it
    ],
)
def test_stored_contamination_flag_shows_only_where_it_is_about_the_mark(
    tmp_path: Path,
    params: dict[str, Any],
    result: dict[str, Any],
    other_flags: list[str],
    shown: bool,
) -> None:
    from sqlmodel import Session

    engine = create_db_engine(tmp_path / "contamination.db")
    migrate(engine)
    row = _detection_row("old", None)
    row.params_json = json.dumps(params)
    flags = [*other_flags, "possible_reference_contamination"]
    row.result_json = json.dumps({"flags": flags, **result})
    with Session(engine) as session:
        session.add(row)
        session.commit()
    assert svc_detections.get_detection_detail(engine, "old").flags == (
        flags if shown else other_flags
    )


# ── deleted sites never leave dangling detection site_ids (ids are reused) ──


def _detection_row(det_id: str, site_id: int | None) -> Any:
    from openearth_api.models import Detection, utcnow_iso

    now = utcnow_iso()
    return Detection(
        id=det_id,
        site_id=site_id,
        source="physics",
        status="candidate",
        method="mbmp",
        scene_id="S",
        scene_time_utc="2018-06-19T07:19:00+00:00",
        params_json="{}",
        result_json="{}",
        array_path="x.npz",
        created_at=now,
        updated_at=now,
    )


def _site_ids_of(engine: Any) -> dict[str, int | None]:
    from sqlmodel import Session, select

    from openearth_api.models import Detection

    with Session(engine) as session:
        return {d.id: d.site_id for d in session.exec(select(Detection)).all()}


def test_delete_site_unlinks_detections_and_reused_id_inherits_nothing(tmp_path: Path) -> None:
    from openearth_api.schemas import SiteIn

    engine = create_db_engine(tmp_path / "orphans.db")
    migrate(engine)
    box = {"kind": "bbox", "west": 53.9, "south": 38.4, "east": 54.0, "north": 38.5}
    site = svc_sites.create_site(SiteIn.model_validate({"name": "A", "bbox": box}), engine)
    settings = Settings(_env_file=None, data_dir=tmp_path)
    svc_detections.insert_detection(engine, settings, _detection_row("d1", site.id))

    svc_sites.delete_site(site.id, engine)
    assert _site_ids_of(engine) == {"d1": None}

    # SQLite reuses the freed id — the new site must start with an empty feed.
    reused = svc_sites.create_site(SiteIn.model_validate({"name": "B", "bbox": box}), engine)
    assert reused.id == site.id
    assert svc_detections.list_detections(engine, reused.id, None, None, 100, 0) == []


def test_insert_detection_unlinks_a_site_deleted_mid_job(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "midjob.db")
    migrate(engine)
    settings = Settings(_env_file=None, data_dir=tmp_path)
    # The site is already gone.
    svc_detections.insert_detection(engine, settings, _detection_row("late", 999))
    assert _site_ids_of(engine) == {"late": None}


@pytest.mark.parametrize("fails", ["array", "payload", "row"])
def test_failed_detection_leaves_no_array_file(
    client: TestClient,
    analyze_ready: None,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
) -> None:
    def write_half_then_fail(fh: Any, **_arrays: Any) -> None:
        fh.write(b"half")
        raise OSError("disk full")

    class RefusingSession(svc_detections.Session):
        def commit(self) -> None:
            raise OSError("database is locked")

    if fails == "array":
        monkeypatch.setattr(svc_detections.np, "savez_compressed", write_half_then_fail)
    elif fails == "payload":
        monkeypatch.setattr(svc_analyze, "_result_payload", lambda *_a: 1 / 0)
    else:
        monkeypatch.setattr(svc_detections, "Session", RefusingSession)
    body = {
        "roi": KORPEZHE_SUB,
        "target_scene_id": "20180619T074619_x",
        "method": "mbsp",
    }
    job = client.post("/api/methane/analyze", json=body).json()
    _wait_status(client, job["job_id"], "failed")
    assert list(test_settings.data_dir.glob("detections/*")) == []


def test_migration6_clears_existing_dangling_site_ids(tmp_path: Path) -> None:
    from sqlmodel import Session

    from openearth_api.models import utcnow_iso

    engine = create_db_engine(tmp_path / "v5.db")
    with engine.begin() as conn:
        for batch in _MIGRATIONS[:5]:
            for stmt in batch:
                conn.exec_driver_sql(stmt)
        conn.exec_driver_sql("PRAGMA user_version = 5")
    with engine.begin() as conn:  # raw SQL: the v5 schema predates the ORM's floor_key
        conn.exec_driver_sql(
            "INSERT INTO sites (id, name, west, south, east, north, created_at) "
            f"VALUES (1, 'live', 0, 0, 1, 1, '{utcnow_iso()}')"
        )
    with Session(engine) as session:
        session.add(_detection_row("kept", 1))
        session.add(_detection_row("orphan", 42))
        session.commit()
    assert migrate(engine) == len(_MIGRATIONS)
    assert _site_ids_of(engine) == {"kept": 1, "orphan": None}
