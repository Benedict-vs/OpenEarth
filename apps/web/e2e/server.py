"""The real OpenEarth API with only the Earth Engine round-trips replaced.

Started by ``playwright.config.ts``; never import it from the packages. Routing,
validation, jobs + SSE, the database, the methane retrieval and the timelapse
renderer/encoder all run for real. What is replaced is each function that would
otherwise contact Earth Engine, plus the image server behind its URLs.

Earth Engine is never initialised here, so a call this file forgot to replace
fails loudly: the API answers with an error and the browser fixture fails the test.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# The renderer fetches its frames over HTTP from this same process.
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

import numpy as np
import pandas as pd
import uvicorn
from fastapi import Response
from PIL import Image

from openearth import providers, timelapse
from openearth.ee import client as ee_client
from openearth.ee.pixels import grid_for
from openearth.ee.render import TileRef
from openearth.methane import detect, scenes
from openearth.methane.conversion import forward_signal, load_lut
from openearth.methane.emit import EmitPlume
from openearth.methane.retrieval import CHIP_BANDS, RetrievalChip
from openearth.methane.wind import ERA5_LAND_HOURLY_ID, WindSample
from openearth.settings import Settings
from openearth_api.app import create_app
from openearth_api.deps import ensure_ee
from openearth_api.services import (
    embeddings,
    emit,
    export,
    inspect,
    thumbnails,
    tiles,
    timeseries,
    unep,
)

# ── Methane scenes over the seeded Korpezhe site (default Lab search period) ──
# date → (metadata complete, plume strength as peak ΔΩ in mol/m²)
SCENES = {
    "20240705": (False, 0.0),  # no view angle: must be skipped, not break the search
    "20240706": (True, 0.11),  # a plume too faint for the mask rule, not for the source test
    "20240708": (True, 0.0),  # WET_GROUND: no plume, but dark patches, one at the source
    "20240710": (True, 0.0),  # plume-free reference
    "20240712": (True, 0.0),  # FLARE: plume-free, but a gas flare burns next to the source
    "20240715": (True, 1.2),  # reference with its own plume at the source
    "20240718": (True, 0.0),  # nearest day, but CLOUDED: the automatic choice must pass over it
    "20240720": (True, 2.4),  # target
    # A year later Sentinel-2C flies here: a target and plume-free days of its own.
    "20250620": (True, 0.0),
    "20250630": (True, 0.0),
    "20250710": (True, 0.0),
    "20250720": (True, 2.4),
    "20250725": (True, 2.4),  # OTHER_2025: taken by Sentinel-2A
}
OTHER_2025 = "20250725"
CLOUDED = "20240718"  # its tile metadata still says 2 % cloud, as real scenes do
FLARE = "20240712"
WET_GROUND = "20240708"
SOURCE_LON, SOURCE_LAT = 54.2, 38.5  # centre of the site, so of the default area


def _scene_features(_roi: object, start: Any, end: Any, max_cloud: float) -> list[dict[str, Any]]:
    out = []
    for day, (complete, _strength) in SCENES.items():
        when = datetime.strptime(f"{day}071631", "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        if not str(start)[:10] <= when.date().isoformat() < str(end)[:10]:
            continue
        properties = {
            "scene_id": f"{day}T071631_{day}T072000_T39SYC",
            "time": int(when.timestamp() * 1000),
            "cloud_pct": min(2.0, max_cloud),
            "relative_orbit": 106,
            "spacecraft": "Sentinel-2C"
            if day.startswith("2025") and day != OTHER_2025
            else "Sentinel-2A",
            "sun_zenith": 25.0,
            "view_zenith": 5.0 if complete else None,
        }
        out.append({"properties": properties})
    return out


def _fetch_chip(scene: scenes.S2Scene, bbox: Any, **_kwargs: object) -> RetrievalChip:
    """Desert-like B11/B12 whose ratio encodes the scene's plume through the real LUT."""
    grid = grid_for(bbox, 20)
    rows, cols = np.indices((grid.height, grid.width))
    row0 = (grid.y0 - SOURCE_LAT) / grid.yscale
    col0 = (SOURCE_LON - grid.x0) / grid.xscale
    along, across = cols - col0, rows - row0  # metres / 20, wind blows to the east
    width = 2.5 + 0.12 * np.clip(along, 0, None)
    shape = np.exp(-0.5 * (across / width) ** 2) * np.exp(-np.clip(along, 0, None) / 25.0)
    shape = np.where(along < 0, shape * np.exp(-0.5 * (along / 2.0) ** 2), shape)
    day = scene.scene_id[:8]
    delta_omega = SCENES[day][1] * shape
    grid_omega, grid_signal = forward_signal(load_lut(), scene.spacecraft, scene.amf)
    signal = np.interp(delta_omega, grid_omega, grid_signal)
    rng = np.random.default_rng(int(day))
    surface = np.random.default_rng(7).normal(0.35, 0.01, rows.shape)  # same ground every pass
    bands = {"B11": surface, "B12": surface * (1 + signal + rng.normal(0, 0.003, rows.shape))}
    bands |= {band: surface * 0.8 for band in CHIP_BANDS if band not in bands}
    if day == CLOUDED:
        cloud = cols < grid.width // 2
        bands = {band: np.where(cloud, 0.75, values) for band, values in bands.items()}
    if day == WET_GROUND:
        patches = np.random.default_rng(3)
        centres = [(row0 + 5, col0 - 4)]
        centres += patches.uniform(0, grid.height, (60, 2)).tolist()
        dark = np.zeros(rows.shape)
        for row, col in centres:
            edge = np.hypot(rows - row, cols - col) / patches.uniform(8, 16)
            dark += 0.12 * np.exp(-0.5 * edge**4)
        bands["B12"] = bands["B12"] * np.exp(-dark)
    if day == FLARE:
        flare = (np.abs(across + 10) <= 1) & (np.abs(along) <= 1)  # 200 m north of the source
        for band, hot in (("B8A", 0.15), ("B11", 0.8), ("B12", 1.4)):
            bands[band] = np.where(flare, hot, bands[band])
    return RetrievalChip(
        scene=scene, grid=grid, bands={b: bands[b].astype(np.float32) for b in CHIP_BANDS}
    )


def _wind(_roi: object, when: datetime, **_kwargs: object) -> WindSample:
    return WindSample.from_uv(when, 3.5, 0.0, ERA5_LAND_HOURLY_ID)


def _emit_plumes(_bbox: object, start: str, *_args: object) -> list[EmitPlume]:
    """One large plume over the source, so that a click on the map's centre hits it."""
    west, east, south, north = (
        SOURCE_LON - 0.1,
        SOURCE_LON + 0.1,
        SOURCE_LAT - 0.1,
        SOURCE_LAT + 0.1,
    )
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return [
        EmitPlume(
            plume_id="emit-1",
            outline={"type": "Polygon", "coordinates": [ring]},
            time_utc=datetime.fromisoformat(start).replace(tzinfo=UTC),
            max_enh_ppm_m=1234.0,
            max_enh_lat=SOURCE_LAT,
            max_enh_lon=SOURCE_LON,
            q_kg_h=None,
            q_sigma_kg_h=None,
            provenance="gee_v001",
            source_scenes=[],
        )
    ]


def _unep_table(dest: Path) -> None:
    """Invented rows in UNEP's format: the plume of the target scene, and an older one."""
    outline = "54.199 38.498, 54.206 38.498, 54.206 38.502, 54.199 38.502, 54.199 38.498"
    header = (
        "id_plume,id_source,tile,tile_date,satellite,lat,lon,ch4_fluxrate,ch4_fluxrate_std,geometry"
    )
    rows = [
        f"{plume},source-1,S2A_MSIL1C_{day}T071631_N0510_R106_T39SYC_{day}T090000,"
        f"{day[:4]}-{day[4:6]}-{day[6:]} 07:16:31+00:00,S2A,{SOURCE_LAT},{SOURCE_LON},{rate},1500,"
        f'"MULTIPOLYGON ((({outline})))"'
        for plume, day, rate in (("plume-1", "20240720", 6500), ("plume-2", "20230720", 4500))
    ]
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join([header, *rows]) + "\n")


def _daily(*_args: object, **_kwargs: object) -> pd.DataFrame:
    index = pd.date_range("2024-06-01", periods=20, name="date")
    return pd.DataFrame({"value": np.linspace(0.2, 0.6, 20), "count": 1}, index=index)


def _write_geotiff(_image: object, _spec: object, _roi: object, _scale: object, dest: Path,
                   **_kwargs: object) -> Path:  # fmt: skip
    Image.fromarray(np.zeros((4, 4), dtype=np.float32)).save(dest, format="TIFF")
    return dest


def _png(width: int, height: int, seed: int = 0) -> bytes:
    colour = (60 + 23 * seed % 120, 110, 80)
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


class _Collection:
    """What the timelapse preflight asks of a collection: how many scenes it holds."""

    def size(self) -> _Collection:
        return self

    def getInfo(self) -> int:
        return 4


def _replace(targets: Iterable[Any], names: Iterable[str], value: object) -> None:
    """Replace each name wherever a target has it; a name no target has stops the server.

    Otherwise a renamed function would silently keep its real, Earth Engine version.
    """
    targets = list(targets)
    for name in names:
        holders = [target for target in targets if hasattr(target, name)]
        if not holders:
            raise AttributeError(f"{name!r} is in none of {[t.__name__ for t in targets]}")
        for target in holders:
            setattr(target, name, value)


def install_fakes(origin: str) -> None:
    counter = iter(range(1, 1_000_000))

    def mint(*_args: object, **_kwargs: object) -> TileRef:
        return TileRef(
            url=f"{origin}/fake-ee/tiles/{next(counter)}/{{z}}/{{x}}/{{y}}",
            expires_at=datetime.now(UTC) + timedelta(hours=4),
            attribution="Fake Earth Engine",
        )

    def thumb_url(*_args: object, dimensions: Any = 512, **_kwargs: object) -> str:
        width, _, height = str(dimensions).partition("x")
        return f"{origin}/fake-ee/thumb/{next(counter)}/{width}/{height or width}"

    def image(*_args: object, **_kwargs: object) -> str:
        return "image"

    composites = [
        "build_mean_composite", "build_date_composite", "build_single_scene",
        "build_methane_anomaly_composite", "get_compare_image", "build_composite",
        "similarity_image", "change_image", "cluster_image",
    ]  # fmt: skip
    _replace([tiles, embeddings, timelapse], composites, image)
    _replace([tiles, embeddings], ["mint_tile_url"], mint)
    _replace([thumbnails, timelapse], ["thumb_url"], thumb_url)
    _replace([tiles, timelapse], ["compute_vis_range"], lambda *_a, **_k: (0.0, 0.8))
    _replace([timelapse], ["rgb_range_stats"], lambda *_a, **_k: (0.02, 0.28))
    _replace([embeddings], ["seed_vector"], lambda *_a, **_k: [0.125] * 64)
    _replace([embeddings], ["available_years"], lambda *_a, **_k: [2022, 2023, 2024])
    _replace([inspect], ["sample_point"], lambda *_a, **_k: 0.42)
    _replace([export], ["export_geotiff"], _write_geotiff)
    _replace([timeseries], ["daily_timeseries"], _daily)
    _replace([providers], ["get_collection"], lambda *_a, **_k: _Collection())
    _replace([ee_client], ["ee_call"], lambda fn, *a, **k: fn(*a, **k))
    _replace([scenes], ["_fetch_scene_features"], _scene_features)
    _replace([detect], ["fetch_chip"], _fetch_chip)
    _replace([unep], ["_download"], _unep_table)  # not Earth Engine, but the internet as well
    _replace([detect], ["sample_wind_at"], _wind)
    _replace([emit], ["list_plumes_gee"], _emit_plumes)
    _replace([emit], ["_fetch_v002_plumes"], lambda *_a: [])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    install_fakes(f"http://127.0.0.1:{args.port}")
    # Explicit settings: no .env, no project, so the user's own data and login stay out.
    data_dir = Path(tempfile.mkdtemp(prefix="openearth-e2e-"))
    app = create_app(settings=Settings(_env_file=None, ee_project=None, data_dir=data_dir))
    app.dependency_overrides[ensure_ee] = lambda: None

    cors = {"access-control-allow-origin": "*"}  # Earth Engine's tiles are cross-origin too

    @app.get("/fake-ee/tiles/{mint}/{z}/{x}/{y}")
    def tile(mint: int, z: int, x: int, y: int) -> Response:
        return Response(_png(256, 256, mint), media_type="image/png", headers=cors)

    @app.get("/fake-ee/thumb/{mint}/{width}/{height}")
    def thumb(mint: int, width: int, height: int) -> Response:
        return Response(_png(width, height, mint), media_type="image/png")

    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
