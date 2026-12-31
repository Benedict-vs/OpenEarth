"""UNEP routes: sources and the same-image comparison (no network, invented rows)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import numpy as np
import pytest
from sqlmodel import Session

from openearth_api.models import Detection, utcnow_iso
from openearth_api.services import unep as svc

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openearth.settings import Settings

_RING = "10.0 49.99, 10.02 49.99, 10.02 50.0, 10.0 50.0, 10.0 49.99"
_TABLE = (
    "id_plume,id_source,tile,tile_date,satellite,lat,lon,ch4_fluxrate,ch4_fluxrate_std,geometry\n"
    "p1,a,S2B_MSIL1C_20240106T100029_N0511_R122_T32UNA_20240106T123445,"
    f'2024-01-06 10:00:29+00:00,S2B,50.0,10.0,4000,1000,"MULTIPOLYGON ((({_RING})))"\n'
)
_SCENE = "20240106T100029_20240106T100025_T32UNA"


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Replaces the download; lists the files it was asked for."""
    calls: list[Path] = []

    def write(dest: Path) -> None:
        calls.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_TABLE)

    monkeypatch.setattr(svc, "_download", write)
    return calls


def _insert(app: FastAPI, settings: Settings, scene_id: str, mask: np.ndarray) -> None:
    grid = {"x0": 9.99, "y0": 50.01, "xscale": 0.0005, "yscale": 0.0005}
    grid |= {"width": 100, "height": 100, "crs": "EPSG:4326"}
    np.savez(settings.data_dir / "detections" / "d.npz", mask=mask, grid=json.dumps(grid))
    now = utcnow_iso()
    row = Detection(
        id="d",
        source="physics",
        status="candidate",
        method="mbmp",
        scene_id=scene_id,
        scene_time_utc="2024-01-06T10:00:29+00:00",
        params_json="{}",
        result_json="{}",
        array_path="detections/d.npz",
        created_at=now,
        updated_at=now,
    )
    with Session(app.state.db_engine) as session:
        session.add(row)
        session.commit()


def test_sources_download_the_table_once(client: TestClient, table: list[Path]) -> None:
    assert table == []  # not at start-up
    body = client.get("/api/methane/unep/sources").json()
    client.get("/api/methane/unep/sources")
    assert len(table) == 1
    assert body["sources"][0]["n_plumes"] == 1
    assert body["table_end"] == "2024-01-06"
    assert "CC-BY-NC-SA" in body["attribution"]


def test_comparison_measures_the_overlap(
    client: TestClient, app: FastAPI, test_settings: Settings, table: list[Path]
) -> None:
    mask = np.zeros((100, 100), dtype=np.uint8)
    mask[25:35, 25:35] = 1  # inside the outline, which spans rows 20-40 and columns 20-60
    _insert(app, test_settings, _SCENE, mask)
    (plume,) = client.get("/api/methane/detections/d/unep").json()["plumes"]
    assert plume["q_kg_h"] == 4000
    assert plume["outline"]["type"] == "MultiPolygon"
    assert plume["mask_in_outline"] == 1.0
    assert plume["outline_covered"] == pytest.approx(100 / 800, abs=0.02)


def test_comparison_without_our_mask_or_without_their_plume(
    client: TestClient, app: FastAPI, test_settings: Settings, table: list[Path]
) -> None:
    _insert(app, test_settings, _SCENE, np.zeros((100, 100), dtype=np.uint8))
    (plume,) = client.get("/api/methane/detections/d/unep").json()["plumes"]
    assert plume["mask_in_outline"] is None
    with Session(app.state.db_engine) as session:
        row = session.get(Detection, "d")
        assert row is not None
        row.scene_id = "20240206T100029_20240206T100025_T32UNA"
        session.add(row)
        session.commit()
    assert client.get("/api/methane/detections/d/unep").json()["plumes"] == []


def test_failed_download_and_unknown_detection(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_dest: Path) -> None:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(svc, "_download", fail)
    assert client.get("/api/methane/unep/sources").status_code == 502
    assert client.get("/api/methane/detections/nope/unep").status_code == 404


def test_a_changed_table_format_is_reported(client: TestClient, test_settings: Settings) -> None:
    path = test_settings.data_dir / "mars_s2l" / svc.TABLE_NAME
    path.parent.mkdir(parents=True)
    path.write_text("id_plume,lat\np1,50.0\n")
    response = client.get("/api/methane/unep/sources")
    assert response.status_code == 502
    assert "unexpected format" in response.json()["detail"]
