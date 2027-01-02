# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# OpenEarth v2

Satellite-based environmental analysis (**Phase 10 complete** — Timelapse Production pass: compositing modes + HLS/Landsat sources, artifact-killer post-processing, the Cut Studio + citable plate; Phase 9 = S2CH4 truth benchmark + ALGO-7 bundle; v1 Streamlit app retired):
Python core library (`packages/core`) + FastAPI backend (`packages/api`) + React/MapLibre
frontend (`apps/web`) + an offline ML training package (`packages/ml`), with a physics-honest
methane detection suite (the Methane Lab), side-by-side Compare, a Timelapse Studio, an
AlphaEarth Embeddings Explorer, and an EMIT plume tier. `docker compose up` serves the whole
stack (see `docs/deploy.md`).

## Commands

```bash
uv sync --all-packages        # whole dev env (uv workspace, Python 3.14 pinned)
uv run pytest                 # offline unit tests — no Earth Engine, run these after changes
uv run ruff check . && uv run ruff format --check .
uv run mypy                   # strict on packages/core AND packages/api
make dev                      # uvicorn :8000 + vite :5173 together (scripts/dev.sh)
make api                      # FastAPI dev server only
make gen                      # regenerate apps/web/openapi.json + src/api/types.gen.ts —
                              #   run after ANY API schema change (CI diff-checks drift)
pnpm --dir apps/web lint && pnpm --dir apps/web typecheck && pnpm --dir apps/web test -- --run
pnpm --dir apps/web format:check   # prettier — CI enforces this too; `format` to fix
make e2e                      # Playwright: built web app + real API, EE replaced (apps/web/e2e); CI job `browser`
OPENEARTH_EE_TESTS=1 uv run pytest -m ee   # live EE tests (real auth only; never CI)
docker compose up --build     # full stack → :8080 (uv api + nginx web, SSE-safe; docs/deploy.md)
```

## Architecture

- `packages/core/src/openearth/` — the science library. **No UI frameworks, ever**
  (`tests/test_no_ui_deps.py` enforces it). Guiding split: *Earth Engine for browsing and bulk
  reduction; NumPy for physics* — everything science-critical runs on plain arrays so it is
  unit-testable offline.
  - `catalog/` — unified dataset catalog. `models.py` (frozen `DatasetSpec`/`ProductSpec`),
    `builtin/{s5p,s2,s1,emit}.py` (`emit` = frozen GEE V001 CH4ENH mirror, flows through the
    generic pipeline — no provider code; Phase 6 compare recipes `DNBR`/`URBAN_HEAT` in s2,
    `FLOOD_VV_CHANGE` in s1 use `ProductSpec.needs_ref`), `presets.py` (ROI presets + 7 methane sites),
    `loader.py` (TOML user datasets → registry user-layer; builtin `DATASETS` never mutates).
  - `providers/` — EE collection builders per source; `__init__.py` is the key/source dispatcher
    (routes the `"methane"` sentinel; non-builtin dataset ids → `generic.py`). `get_compare_image`
    renders a `needs_ref` two-window recipe: masked mean composites of the raw bands over a
    reference (`pre_`) + request (`post_`) window, then the product's `pre_`/`post_` expression;
    the single-window `get_collection` refuses `needs_ref` loudly.
  - `ee/` — `client.py` (`ee_call()` = global semaphore + tenacity retry on quota/timeout;
    ALL blocking EE round-trips go through it), `render.py` (tile/thumb/GeoTIFF URL minting;
    `TileRef.expires_at` for the ~4 h getMapId lifetime), `pixels.py` (`computePixels` chip
    fetch: pure EPSG:4326 grid math + tiling, offline-tested; used by export, reused Phase 3).
  - `export.py` — GeoTIFF writer: fast `getDownloadURL` path < 32 MB, windowed `computePixels`
    assembly above.
  - `methane/` — the physics suite (theory in `docs/methane_methods.md`). `wind.py` (ERA5;
    `wind_to_deg`/`wind_from_deg` distinct tested conventions; `sample_wind_at` +
    `sample_wind_field`). `constants.py` (cited literature + declared modeling constants),
    `conversion.py` (loads reporting `data/ch4_lut_v6.npz` = v5 plus a Sentinel-2C curve, Phase 7 ΔΩ grid −0.5→6.0 so MBSP
    blowups invert to finite columns; ΔR→ΔΩ→ΔXCH4 — pure, strict mypy;
    `load_mask_lut` = frozen `ch4_lut_mask.npz` used ONLY to build footprints, decoupled from
    the reporting LUT so masks are invariant to LUT recalibration — Phase 3.5 Stage 2),
    `scenes.py` (S2 L1C search + `pick_reference`, excludes the same-overpass tile; Phase 8
    `pick_reference_set` = nearest-k with orbit AND spacecraft HARD for the composite; a 2C day is offered to 2C targets only, §8.11; ALGO 9: a single automatic
    reference is the first of `rank_references` that passes the pixel check `evidence.reference_quality`; since ALGO 17 a composite leaves out its days that fail it),
    `retrieval.py` (calibrated MBSP/MBMP on `computePixels` chips; bands are unpadded B4/B3/B2),
    `plume.py` (robust-σ threshold + components + outline; ALGO 8 joins a mask to the source through
    the un-opened threshold when nothing solid sits there → `source_linked`), `source_plume.py` (ALGO 19, §8.12: with a source point and a
    reference, B12 predicted from the other bands and all reference days, a plume-shaped test at the source, and its outline + rate;
    it overrules the mask rule there — `source_mark_rejected` — and never runs without a source, so noise floors and blind scans are unaffected), `rate_range.py` (ALGO 20, §8.13: where UNEP's rate lies given our rate and the darkness of the mark;
    only for outlines of the source test, never an interval around the true emission), `ime.py` (IME + seeded joint MC;
    `quantify(mask_field=…)` thresholds the frozen-LUT ΔΩ, IME uses reporting ΔΩ),
    `detect.py` (7-step cancellable orchestrator; `analyze(reference_mode="single"|"composite")` —
    default `"composite"` since ALGO 15: median-composite MBMP reference, k=5, median-AMF + spread flag,
    single fallback below 3 usable days (§8.9); a pinned `reference_scene_id` always runs alone. The evidence is the
    pre-registered test in `docs/methane_methods.md` §8.7 — the Phase 8 A/B is VOID (duplicate overpasses
    in the member sets), never cite it. Scripts that freeze numbers name their mode or pin their reference), `tropomi.py` (S5P screening),
    `validation.py` (IMEO/SRON parse + cross-match; Phase 7 unit-safe importer — explicit
    `rate_unit` + per-alias scaling, no unit guessing, `rates_dropped` for out-of-range),
    `unep.py` (UNEP MARS-S2L table: known sources + same-image comparison; CC-BY-NC-SA, downloaded at run
    time, never committed; **no retrieval/mask/rate module may import it** — tested), `channels.py` (Phase 5 ML input stack:
    5 physics channels — MBMP/MBSP ΔR + B12/B11 ratio + SWIR — via `build_channels`/`normalize`/
    `pad_to_multiple`/`candidates_from_prob`; pure NumPy, byte-identical for training and serving),
    `ime.emission_over_mask` (single-pass IME over a given mask, no MC — used by the ML scan's Q).
    LUT v4 = layered US-Std background +
    H₂O/CO₂ interfering absorbers + TSIS-1 solar weighting, generated **offline** by
    `scripts/generate_ch4_lut.py` (`uv run --group lut …`, HITRAN+SRFs+committed data extracts);
    HAPI must never be imported under `packages/`. Reproduce events with
    `scripts/validate_events.py` (2-event gate) or `scripts/calibration_harness.py` (140 published rates, Lab
    settings, repeatable from `data/calibration_cache` with `--offline`; `--config pinned` = the 17 old events; §8.10);
    17 published-truth scenes with recorded ALGO 7 results: `scripts/data/published_plumes_v1.json` (§8.4).
    `emit.py` (Phase 6 EMIT plume tier, `wind.py` pure+EE split): `parse_v002_geojson` (tolerant
    LP DAAC/portal parser, `"NA"`→None), `list_plumes_gee` (frozen V001 CH4PLM; outline =
    `reduceToVectors` over the `gt(0)` mask — integral-band requirement), `cross_match` (≤5 km/≤3 d),
    `dedup_plumes`, `gee_available` (cutoff 2024-10-26). No earthaccess here — see the API rule.
  - `embeddings.py` — **top-level, not methane science.** AlphaEarth 64-band unit-norm annual
    embeddings: `similarity_image` (dot = cosine), `change_image` (1−cos), `cluster_image` (seeded
    wekaKMeans), `seed_vector`, `available_years` (probes the live collection). CC-BY `ATTRIBUTION`
    is mandatory wherever a layer shows.
  - `geometry.py` — `BBox`/`PolygonROI` validate on construction; pure-python `is_global`,
    aspect math (no EE round-trips).
  - `timelapse.py` — Phase 4 base + Phase 10 production pass; the only timelapse module that
    contacts EE. The pure steps are siblings: `timelapse_windows.py` (`frame_windows`:
    interval/monthly/quarterly stepping), `timelapse_annotate.py` (`scale_bar_spec`/
    `render_colorbar`/`annotate_frame`), `timelapse_post.py`, `timelapse_movie.py`. `render_frames`
    (one geometry + ONE exposure per render; per-window `build_composite(mode=mean|median|
    clearest)` over the source ladder — primary → HLS on empty when enabled — → `thumb_url` →
    PNG fetch → post-processing → burn-in, dense re-index, empty-vs-failed status, atomic
    **manifest v2**: per-frame `{source, valid_fraction, filled_fraction}` + `composite`/`post`/
    `native_max_dim`/`tone`). `timelapse_movie.py`: `encode_movie` (mp4/webm via imageio-ffmpeg at
    explicit constant quality `X264_CRF` 18 / `VP9_CRF` 30 — never imageio's implicit quality
    default — gif via Pillow) + cards, crops, watermark. Fully-auto RGB vis = sampled sequence exposure (`rgb_range_stats` p1/p99 on
    ≤5 windows → envelope; HDR sequences get ONE fixed highlight-shoulder LUT recorded as
    manifest `tone`, so snow keeps texture without exposure pumping). Resolution may upscale
    past native (decision-9 REVERSED in acceptance): `native_max_dim` is a readout, not a
    clamp. Frames fetched with an injectable `urllib` `FetchFn` — no HTTP dep in core.
  - `timelapse_post.py` — Phase 10 pure post layer (NumPy/scipy, zero EE): `forward_fill`
    (2-window staleness cap) + `blend_fill_seams` (borrowed regions exposure-matched ±15% and
    feathered toward measured pixels — writes ONLY inside the fill mask, provenance untouched),
    `deflicker` (luminance anchor ±20%), `grade` (natural/vivid/cinematic + b/c/s),
    `tint_holes`, and the sequence-exposure math (`resolve_sequence_exposure`/
    `highlight_shoulder_lut`). Honesty wall enforced in code — every modifier raises
    `NonDisplayFrameError` on non-RGB products; display frames only, never data values.
  - `composites.py` — `build_composite(mode=…)`: mean (legacy default, byte-identical alias),
    median, clearest (S2: qualityMosaic on inverted s2cloudless; HLS/Landsat: masked median).
    `providers/hls.py` (merged HLSS30+L30, Fmask bits 1|2|3, **pre-scaled floats — never
    re-scale**) and `providers/landsat.py` (LT05/LE07/LC08/LC09, QA_PIXEL bits 1|3|4, SR scale
    ×0.0000275−0.2, per-spacecraft RGB mapping, post-2003 L7 composite-only guard).
- `packages/api/src/openearth_api/` — FastAPI layer (`routers/` thin, `services/` do the work).
  `create_app()` must stay EE-free AND DB-free at creation time — `scripts/export_openapi.py`
  and web CI rely on it; the DB engine + EE init happen in the lifespan. EE-touching routes
  depend on `deps.ensure_ee`. One diskcache tier (`cache.py`, sha256 canonical-JSON keys +
  `ALGO_VERSION` — now **20**: a rate at a given source carries a measured range in place of the ±, §8.13; 19 = at a given source the source test decides, outlines and measures, §8.12; 18 = Sentinel-2C is analysed, §8.11; 17 = a composite leaves out the days that fail the pixel check, §8.9; 16 = only flags that held up on UNEP's images are left, §8.8, and the Lab shows them as three plain warnings, `apps/web/src/lib/warnings.ts`; 15 = the automatic reference is the composite, §8.7; 13 = the hint `possible_plume` of 11 is gone, §8.5 (`methane/shape.py` still gives the stored score and the visible rate); 12 = composite reference medians the B12/B11 ratio, §7.1; 10 = flag `blind_ground`; 9 = pixel check of references, §7 of the methods doc); tile URLs are never cached. Tests fake EE by monkeypatching the core fns
  imported by name into `services/*`. **earthaccess never appears under `packages/core`** — it
  is an `api` dependency, **lazy-imported inside `services/emit.py`** so `create_app()` stays
  credential-free; Earthdata auth is env-only (`EARTHDATA_TOKEN` / `~/.netrc`, never committed).
  - **Jobs + SSE** (`jobs.py`): in-process `JobManager` over SQLite (WAL; one event-loop
    writer), runners off-loop via `asyncio.to_thread`; `points` events are live previews, the
    result is refetched on `done`. `db.py` migrations are `PRAGMA user_version` DDL batches —
    append, never edit (migration 1 = `jobs`; migration 2 = `aois`/`workspaces`; migration 3 =
    `sites`/`detections`/`reference_events`, plus a per-connection `busy_timeout` so the analyze
    runner inserts its own detection row off-loop; migration 4 = `renders`, written off-loop by
    the timelapse runner too; migration 5 = `detections.emit_json` ALTER-ADD — EMIT cross-match
    evidence, NULL = "never checked").
  - **Analysis routes**: `timeseries` (chunked coarse→fine series job → parquet-bytes cache),
    `export` (GeoTIFF job / sync PNG / CSV), `inspect` (point sample), `wind` (point + field),
    `aois` + `workspaces` (plain CRUD, 409 on duplicate name; versioned `WorkspaceState`).
  - **Request/response models**: `schemas/`, one module per subject, all re-exported — import from
    `openearth_api.schemas`.
  - **Methane routes** (`routers/methane.py`, `services/methane_{sites,analyze,detections,screening,
    validation}.py`): sites CRUD (7 seeded in the lifespan), scene search, the `methane_analyze` job (SSE progress → `{detection_id}`;
    runner writes the detection row + npz artifact off-loop), detection feed/detail (`source`
    filter param; read-derived `physics_agreement` {agree/physics_elsewhere/physics_no_plume/
    physics_not_run}, compared by place — no migration; `_RETIRED_FLAGS` hides flags of old rows), overlay PNG
    (`services/methane_render.py`), `array.npz`, the `methane_screening` job, and the validation
    importer/cross-match. Noise floor: `services/noise_floor.py` loads frozen
    `data/noise_floor_v4.json` (one reference) and `noise_floor_v6.json` (composite): per-site + pooled floors
    from identical `analyze` on plume-free scenes, served as static Lab context (`get_site_floor`) for the
    kind of reference a run will use, never as a verdict on a result. `POST /tiles` `methane_ref`
    unlocks the `CH4_ANOMALY` quicklook (builder products still 422 without it);
    `TilesRequest.auto_range` derives the vis range from `compute_vis_range` into the mint + legend.
    `TilesRequest.ref` (a `DateRangeIn`, distinct from `methane_ref`) drives `needs_ref` compare
    products through `get_compare_image` (422 without it); `build_image` is shared, so
    tiles/thumbnail/export all get the compare path.
  - **EMIT tier** (`routers/methane.py`, `services/emit.py`): `GET /methane/emit/plumes`
    (w/s/e/n + window → GEE V001 and/or earthaccess V002, de-duplicated, cached ~1 day) and
    `POST /methane/detections/{id}/emit-match` (cross-match → writes `emit_json`; feed rows carry
    `emit_matches`). EMIT is **independent evidence on a detection, not a `source`** — decoupled
    from the physics/ML feed. V002 fetch downloads only the `CH4PLMMETA` asset; missing Earthdata
    creds → 502.
  - **UNEP layer** (`services/unep.py`): `GET /methane/unep/sources` and `GET /methane/detections/{id}/unep`
    (their outline + rate for the same datatake, computed on read, nothing stored). A comparison, not
    evidence: it sets no verdict, and an empty list never means plume-free.
  - **Embeddings** (`routers/embeddings.py`, `services/embeddings.py`): `POST /embeddings/{similarity,
    change,cluster}` → `TileRef` (+ `seed_norm` / `n_clusters`) and `GET /embeddings/years`. All
    `ensure_ee`; seed vectors cached, tile URLs not; years validated against the live collection.
  - **ML tier** (`routers/methane.py`, `services/ml.py`): `POST /methane/ml/scan` (`methane_ml_scan`
    job → `{detection_ids}`; each hit a `source="ml"` detection row with single-pass Q + a
    `disagreement` flag, written off-loop; npz adds a `prob` map so the overlay/`array.npz` routes
    serve it unchanged) and `GET /methane/ml/status` (Settings). Lazy `ort.InferenceSession` (CPU) +
    manifest — missing model = 503 at submit, `create_app()` stays model-free. **onnxruntime only,
    never torch**; the model is a candidate ranker requiring human review, never autonomous. The ML
    scan stays **single-reference** (`pick_reference`, a guarded comment) — the composite reference
    is a physics-analyze option only; a composite would break channel parity with training.
  - **Timelapse routes** (`routers/timelapse.py`, `services/timelapse_{render,preflight,gallery}.py`): the `timelapse`
    render job (SSE `frame` events → `{render_id}`; runner writes the `renders` row + frames +
    manifest + movie off-loop), gallery list, detail (row + manifest), immutable frame PNGs,
    movie download, delete (409 while running). Artifacts at `data_dir/timelapse/{render_id}/`.
    Phase 8 resilience: `render_frames` degrades a failed frame to `failed` (dead-pipeline breaker
    aborts only on *consistent* EE failure) and, on cancel with ≥1 frame, RETURNS a `cancelled=True`
    manifest — the runner keeps it as a "partial" row (status `cancelled` + `frame_count`, no enum
    change/migration) with a movie when ≥2 frames. `TimelapseRequest.tween` (0–4) cross-fades at
    encode time (`encode_movie(tween=…)`, fps scaled by tween+1); the GIF cap is post-expansion.
    Web "Stop render" hits the existing `DELETE /jobs/{job_id}`. Phase 10 schema v2 (all
    defaulted legacy): `preset` (a provenance label — the client expands it), `composite`,
    `cloud_display` (`composite|raw|tint:#hex`), `gap_fill`, `deflicker`, `grade`,
    `fallback_source`, `draft` (480p mp4 proof → "Render final"), `extras` (title/end cards,
    watermark, 1:1/9:16 crop re-encodes), `duration_s` XOR `fps` (one `plan_fps` compiler),
    `max_dim ≤ 3840` (UPSCALING ALLOWED — the native limit is manifest/UI honesty, not a
    clamp); `POST /timelapse/preflight` = per-window scene counts over the ladder + the native
    limit, briefly cached; still endpoint + `download?variant` serve extras.
- `packages/ml/` (dist `openearth-ml`) — **offline** U-Net training/eval/export; **torch + smp live
  here only, never in core/api** (`test_no_ml_deps.py` enforces it). `data.py` (npz chip dataset,
  GroupKFold by **site-cluster** — sites <5 km single-linkage-merged, `assert_no_fold_overlap` guard,
  reflect-pad train/serve), `labelq.py` (net-negative-ΔΩ label gate), `models.py` (resnet18 U-Net,
  in_channels=5), `train.py`/`eval.py` (typer CLIs; Phase 7 v2 protocol — inner-val early-stop +
  threshold selection, both-sides sweeps, scene-level F1 vs the `−ΔR_MBMP` baseline → frozen
  `scripts/data/ml_eval_v2.json`; `ml_eval_v1.json` kept as protocol-invalid history),
  `export.py` (ONNX opset 18, dynamic HW + torch↔ORT parity test). Imports channel-building from core
  so training and serving share it. **License wall**: CH4Net is CC-BY-NC-ND 4.0 & gated — nothing
  derived (chips/masks/weights/onnx/manifest) is ever committed; it all lives under git-ignored
  `data_dir/ml/`, and the ND term blocks publishing the weights. CI trains nothing / makes no EE
  calls. See `docs/methane_methods.md` §9.
- `apps/web/` — Vite + React + TS (pnpm, NOT a uv member). Thin imperative MapLibre binding
  (no react-map-gl). **No-refetch rule**: layer controls only touch paint/layout/moveLayer;
  re-mints go through `setTiles` on the existing source. API types are generated
  (`src/api/types.gen.ts` — never edit; run `make gen` after API schema changes).
  Views: `App.tsx` renders the switch, but view state lives in `uiStore` (Phase 8) so a feature
  can `navigate(view)` without prop-drilling. Views: Explore, Compare (`@maplibre/maplibre-gl-compare`,
  two per-instance maps), Methane Lab (EMIT plume overlay + match chip; compare products get a
  reference-window picker in the LayerPanel), Timelapse Studio (Phase 10 "Cut" editing suite:
  program monitor + preflight availability filmstrip + preset cards (Showcase/Survey/Every
  pass/Seasonal — full recipes expanded client-side in `lib/presets.ts`) + grade inspector +
  per-frame QC badges reading manifest v2; finished renders export the citable **plate** PNG
  client-side (`lib/plate.ts`) from manifest data only), Embeddings Explorer (own map;
  similarity/change/cluster; CC-BY footer), Settings. Explore's **wind particle layer**
  (`src/map/wind/`) is a vendored webgl-wind MapLibre custom layer (ISC; GPU state texture,
  streaks projected through the map matrix) fed by `/wind/field` — no deck.gl, no API change.
  - **Time model (Phase 8)** — one **window** (`{center, halfDays}`; `dateStore` v2) + one
    **period** (`{start, end}`), shared everywhere via `lib/timeWindow.ts` + `TimeWindowPicker`/
    `PeriodPicker`. A window compiles to `composite:"mean"` over `windowMeanDates` (exclusive-end
    range = the old `date_window` semantics) — NEVER `date_window`, so a ±45/custom width never
    rides the tiles `half_window_days ≤ 30` cap (tiles schema untouched). Workspace state is v2
    (window+period); `applyWorkspace` migrates v1 losslessly. Explore's **Preview** transport
    (AnimationBar) is buffer-aware — `advanceFrame` holds on an unready pooled frame (never advances
    past the ready frontier; reads a synchronous status ref, not the one-render-behind state).
    Finished-render playback is the gallery's "Play on map" → `playbackStore` + a docked
    `features/timelapse/PlaybackBar` on the Explore map (not the old AnimationBar Playback mode).

## Conventions

- **Data key + source**: `get_product("s2", "NDVI")` or v1-style `resolve_product("MBSP", "methane")`.
- **ROI**: pass `BBox`/`PolygonROI` models, not raw tuples or `ee.Geometry` (convert at the EE
  boundary via `.to_ee_geometry()`).
- **S2 collections**: L2A SR by default; methane proxies pin L1C TOA via catalog `collection_id`
  (deliberate — retrieval literature). Don't "fix" that.
- **Products needing dedicated builders** (e.g. `CH4_ANOMALY`) carry `builder=` in the catalog;
  the generic pipeline refuses them by design.
- **Config**: pydantic-settings, env prefix `OPENEARTH_` (`.env.example`).
- Typographic characters (−, –, ×) in catalog description strings are intentional UI text
  (RUF001-003 disabled).

## Testing & verification

- Unit tests live in `packages/core/tests` and MUST pass with zero EE calls / no credentials.
- Live EE tests are `@pytest.mark.ee` (deselected by default via `addopts`).
- Browser tests live in `apps/web/e2e`. `server.py` runs the real API (jobs, DB, retrieval,
  frame renderer) and replaces only the functions that contact Earth Engine; EE is never
  initialised there, so an unreplaced call fails the test. `fixtures.ts` fails any test with an
  uncaught page error, a failed API call or a request to another host. A new EE-touching route
  needs its replacement in `server.py`. They do not check real imagery: changes to EE code or the
  retrieval still need a live run.
- mypy is strict; modules wrapping EE chains have `warn_return_any` scoped off in root
  `pyproject.toml` (ee's methods return Any — that's the library, not us).
