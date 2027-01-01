#!/usr/bin/env python
"""Methane calibration harness: our emission rates against published ones.

Runs ``openearth.methane.detect.analyze`` on every event of ``scripts/data/calibration_events.json``
and compares the rate with the one published for the same Sentinel-2 image.

    uv run python scripts/calibration_harness.py                                # print
    uv run python scripts/calibration_harness.py --compare 5.5                  # diff
    uv run python scripts/calibration_harness.py --freeze-as 5.6                # write
    uv run python scripts/calibration_harness.py --config pinned --compare 5.4

Two configurations:

- ``lab`` (default): what a user of the Methane Lab gets. MBMP, the automatic composite reference,
  a 10 km box around the source. All events.
- ``pinned``: the 17 events of 2026-07 with the method, box and reference day written in the file.
  Baselines v3 to v5.4 were made like this.

**Repeating a run.** Every answer from Earth Engine (scene lists, image chips, wind) is kept in
``data/calibration_cache/``. After a change of the masks or the rates the same command measures the
whole set again from identical input, in minutes and without a download. ``--offline`` makes sure
of that: it stops where an answer is missing or damaged. The answers are what our own fetching code
made of Earth Engine's data, so the folder says what it was made with (``fetched_with.json``) and
is refused when the bands, the pixel size or the collections are others. Raise ``_FETCH_VERSION``
when that code changes in another way. Delete the folder to fetch everything again. ``--compare``
names events whose reference days have changed.

**Baselines are append-only.** ``--freeze-as`` refuses to write over an existing file.

An event counts only when our mask lies on the published plume: it must overlap the outline
UNEP-IMEO publishes for that scene or, where there is none, be at the source. A blob elsewhere is
some other object, and its rate says nothing about this source. Such an event is excluded as
``not_detected`` with its rate kept in ``q_off_plume_t_h``. A mask with more than 20 % of its pixels
outside the range of the conversion to a column is excluded too, its rate in
``q_out_of_range_t_h``. Neither rule looks at the published rate.

**How to read the numbers** (docs/methane_methods.md §8.10). The centre is the median of
ours/published, with an interval from resampling whole sources. Both rates are noisy, so the ratio
falls when events are sorted by the published rate and rises when they are sorted by ours, even
without any bias; ``rate_classes`` gives both, and the geometric mean of the two. The list is cut
at a published rate, which lowers the median as well. UNEP's rates are
estimates from the same image, so agreement with them is not accuracy:
``--events scripts/data/independent_events.json`` holds rates measured in another way.

The outlines are CC BY-NC-SA 4.0 and stay out of this repository: the plume table is
downloaded to ``data/mars_s2l/`` on first use, and a baseline stores only how much of
our mask lies inside the outline.

A ``no_plume`` result is a recorded exclusion. An event whose analysis fails is recorded too, but
the run then ends with an error and writes no baseline. CI never executes this; offline tests check
the files and the arithmetic.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import inspect
import itertools
import json
import math
import os
import pickle
import re
import subprocess
import sys
import threading
import urllib.request
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from openearth.catalog.builtin.s2 import S2_COLLECTION_ID
from openearth.ee.client import initialize
from openearth.geometry import BBox
from openearth.methane import detect
from openearth.methane.conversion import load_lut
from openearth.methane.detect import DetectionResult, analyze
from openearth.methane.ime import McParams, u_eff_ms
from openearth.methane.metrics import (
    cluster_bootstrap_ci,
    factor_holding,
    log_scatter,
    median_ratio,
    share_within_sigma,
    slope_through_origin,
    spearman,
    theil_sen_slope,
)
from openearth.methane.retrieval import CHIP_BANDS, fetch_chip
from openearth.methane.unep import TABLE_NAME, TABLE_URL, Outline, outline_overlap, parse_outline
from openearth.methane.wind import ERA5_LAND_HOURLY_ID, GLOBAL_ERA5_HOURLY_ID
from openearth_api.cache import ALGO_VERSION

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVENTS_PATH = _REPO_ROOT / "scripts" / "data" / "calibration_events.json"

_OUTLINES_PATH = _REPO_ROOT / "data" / "mars_s2l" / TABLE_NAME
_CACHE_DIR = _REPO_ROOT / "data" / "calibration_cache"
_PLUME_ID_RE = re.compile(r"id_plume=([0-9a-f-]+)")
_SOURCE_ID_RE = re.compile(r"id_source=([0-9a-f-]+)")

_MC = McParams(n=500, seed=0)
_MIN_QUANTIFIED = 10
# The Lab's default analysis area around a source (apps/web/src/lib/analysisArea.ts).
LAB_BOX_KM = 10.0
# Classes of rate (t/h) for the share found and the ratio; fixed before the events were run.
RATE_CLASSES = (5.0, 8.0, 12.0, 20.0, math.inf)
# Cached answers are only good for the code that fetched them: raise this when it changes its
# meaning in a way that _fetched_with() does not show.
_FETCH_VERSION = 1
# Events at a time. analyze() is thread-safe and every Earth Engine call passes ee_call's limit.
_WORKERS = 8
# A retrieval whose plume mask is dominated by out-of-validity pixels is outside the
# forward model's range — MBSP surface structure over heterogeneous terrain inverts to
# huge columns. A *documented exclusion*, published-value-blind, never a silent drop or
# crash. See docs/methane_methods.md §8 (MBSP applicability).
#
# Decoupled from the LUT grid edge on purpose (fix 3 / Tier 1 F3): the v5 grid extends to
# 6.0, so "fraction at the grid edge" no longer catches MBSP surface blowups (they now
# invert to large *finite* columns). The bound stays at the old v4 edge so
# campeche/caspian-class exclusions are stable across the grid extension.
MBSP_VALIDITY_DELTA_OMEGA = 3.0  # mol/m²
_INVALID_FRACTION_MAX = 0.20
# Begins the reason of an event whose analysis raised: a fault of the run, not a result.
_FAILED = "analyze failed"


# ── Aggregate diagnostics ──
# The metric functions (slope_through_origin, median_ratio, log_scatter,
# theil_sen_slope, spearman) moved to openearth.methane.metrics (Phase 9 Stage 1)
# so the S2CH4 benchmark shares them verbatim; unit-tested there. This file's
# aggregates() dict shape is unchanged.


def aggregates(
    q_ours: list[float],
    q_pub: list[float],
    *,
    sigma_ours: list[float] | None = None,
    sigma_pub: list[float] | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    a = np.asarray(q_ours, dtype=np.float64)
    p = np.asarray(q_pub, dtype=np.float64)
    rho, pval = spearman(a, p)
    out: dict[str, Any] = {
        "n_quantified": len(a),
        "slope_through_origin": slope_through_origin(a, p),
        "median_ratio": median_ratio(a, p),
        "log_scatter": log_scatter(a, p),
        "theil_sen_slope": theil_sen_slope(a, p),
        "spearman_rho": rho,
        "spearman_p": pval,
    }
    if sources is not None:
        out["n_sources"] = len(set(sources))
        if len(set(sources)) > 1:
            out["median_ratio_ci95"] = cluster_bootstrap_ci(median_ratio, a, p, sources)
            slope_ci = cluster_bootstrap_ci(slope_through_origin, a, p, sources)
            out["slope_through_origin_ci95"] = slope_ci
            out["median_ratio_without_one_source"] = _leave_one_out(a, p, sources)
        out["factor_68"] = factor_holding(a, p, 0.68)
        out["factor_95"] = factor_holding(a, p, 0.95)
    if sigma_ours is not None:
        so = np.asarray(sigma_ours, dtype=np.float64)
        out["share_within_our_sigma"] = share_within_sigma(a, p, so)
        if sigma_pub is not None:
            sp = np.asarray(sigma_pub, dtype=np.float64)
            out["share_within_both_sigmas"] = share_within_sigma(a, p, np.hypot(so, sp))
    return out


def _leave_one_out(
    a: np.ndarray[Any, Any], p: np.ndarray[Any, Any], sources: list[str]
) -> tuple[float, float]:
    """Lowest and highest median ratio when any single source is left out."""
    names = np.asarray(sources)
    medians = [median_ratio(a[names != s], p[names != s]) for s in sorted(set(sources))]
    return min(medians), max(medians)


def rate_classes(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Share found and median ratio per class of rate.

    Sorted by the published rate the ratio falls, sorted by ours it rises: both rates are noisy,
    and sorting by one collects its errors. The geometric mean collects half of each. The lowest
    class reads low in every sorting, because the list is cut at a published rate.
    """
    found = [r for r in rows if not r["excluded"]]

    def ratio(r: dict[str, Any]) -> float:
        return float(r["q_ours_t_h"] / r["published_q_t_h"])

    keys: dict[str, Callable[[dict[str, Any]], float]] = {
        "published": lambda r: float(r["published_q_t_h"]),
        "ours": lambda r: float(r["q_ours_t_h"]),
        "geometric_mean": lambda r: math.sqrt(r["q_ours_t_h"] * r["published_q_t_h"]),
    }
    out: dict[str, list[dict[str, Any]]] = {}
    for name, key in keys.items():
        out[name] = []
        for low, high in itertools.pairwise(RATE_CLASSES):
            inside = [r for r in found if low <= key(r) < high]
            entry: dict[str, Any] = {
                "from_t_h": low,
                "to_t_h": high if math.isfinite(high) else None,
                "n_found": len(inside),
                "median_ratio": float(np.median([ratio(r) for r in inside])) if inside else None,
            }
            if name == "published":  # only here is the number of misses known
                entry["n_events"] = sum(low <= key(r) < high for r in rows)
            out[name].append(entry)
    return out


# ── Live run ──


def lab_box(lon: float, lat: float, km: float = LAB_BOX_KM) -> BBox:
    """The square the Lab draws around a source (``analysisAreaToBBox`` in analysisArea.ts)."""
    half_lat = km / 111.32 / 2
    half_lon = km / (111.32 * math.cos(math.radians(lat))) / 2
    return BBox(lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat)


class CacheMissError(RuntimeError):
    """An offline run asked for something that was never downloaded, or cannot be read."""


def _fetched_with() -> dict[str, Any]:
    """What a cached answer depends on besides the arguments of the call."""
    return {
        "version": _FETCH_VERSION,
        "images": S2_COLLECTION_ID,
        "bands": list(CHIP_BANDS),
        "scale_m": inspect.signature(fetch_chip).parameters["scale_m"].default,
        "wind": [ERA5_LAND_HOURLY_ID, GLOBAL_ERA5_HOURLY_ID],
    }


_UNREADABLE = object()


def _read_answer(path: Path) -> Any:
    """A cached answer, or ``_UNREADABLE``: damaged, or made by a class that has moved."""
    try:
        return pickle.loads(zlib.decompress(path.read_bytes()))
    except (zlib.error, pickle.UnpicklingError, EOFError, ImportError, AttributeError):
        return _UNREADABLE


class EarthEngineCache:
    """Keeps what ``analyze`` asks Earth Engine for on disk, so a run can be repeated exactly.

    It replaces the three functions through which ``detect`` reaches Earth Engine. The files are
    pickles of our own objects in our own data folder: never load one from elsewhere.
    """

    NAMES = ("list_scenes", "fetch_chip", "sample_wind_at")

    def __init__(self, folder: Path, *, offline: bool = False) -> None:
        self.folder = folder
        self.offline = offline
        self.downloaded = 0
        self.missed = 0
        self._lock = threading.Lock()
        self._ready = False
        folder.mkdir(parents=True, exist_ok=True)
        note = folder / "fetched_with.json"
        if not note.exists():
            note.write_text(json.dumps(_fetched_with(), indent=2) + "\n")
        elif json.loads(note.read_text()) != _fetched_with():
            raise RuntimeError(
                f"{folder} was filled by other fetching code (see {note.name}): "
                "move it away or delete it, and run without --offline"
            )

    def install(self) -> None:
        for name in self.NAMES:
            setattr(detect, name, self._cached(name, getattr(detect, name)))

    def _cached(self, name: str, live: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            # A scene is told by its id: its metadata may come back in another order.
            parts = [getattr(a, "scene_id", None) or repr(a) for a in args]
            named = sorted((k, repr(v)) for k, v in kwargs.items())
            digest = hashlib.sha256(json.dumps([name, parts, named]).encode()).hexdigest()
            path = self.folder / f"{digest}.pkl.z"
            if path.exists() and (answer := _read_answer(path)) is not _UNREADABLE:
                return answer
            if self.offline:
                with self._lock:
                    self.missed += 1
                raise CacheMissError(f"not in the cache: {name}")
            self._connect()
            value = live(*args, **kwargs)
            partial = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}")
            partial.write_bytes(zlib.compress(pickle.dumps(value), 3))
            partial.rename(path)
            with self._lock:
                self.downloaded += 1
            return value

        return call

    def _connect(self) -> None:
        with self._lock:
            if not self._ready:
                initialize()
                self._ready = True


def _load_events(path: Path = _EVENTS_PATH) -> list[dict[str, object]]:
    with open(path) as fh:
        return json.load(fh)["events"]  # type: ignore[no-any-return]


def _git_hash() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except Exception:
        return "unknown"


def source_key(event: dict[str, object]) -> str:
    """One name per source: UNEP's source id, the site where given, else the event id."""
    match = _SOURCE_ID_RE.search(str(event.get("source_ref", "")))
    return match.group(1) if match else str(event.get("site") or event["id"])


def load_outlines(events: list[dict[str, object]], *, offline: bool = False) -> dict[str, Outline]:
    """Published plume outlines by event id; an event without a MARS-S2L id has none."""
    plume_ids = {
        match.group(1): str(e["id"])
        for e in events
        if (match := _PLUME_ID_RE.search(str(e["source_ref"])))
    }
    if not plume_ids:
        return {}
    if not _OUTLINES_PATH.exists():
        if offline:
            raise CacheMissError(f"UNEP's outlines are not at {_OUTLINES_PATH}")
        _OUTLINES_PATH.parent.mkdir(parents=True, exist_ok=True)
        partial = _OUTLINES_PATH.with_suffix(".part")
        urllib.request.urlretrieve(TABLE_URL, partial)
        partial.rename(_OUTLINES_PATH)
    csv.field_size_limit(sys.maxsize)
    with open(_OUTLINES_PATH, newline="") as fh:
        outlines = {
            plume_ids[line["id_plume"]]: parse_outline(line["geometry"])
            for line in csv.DictReader(fh)
            if line["id_plume"] in plume_ids
        }
    missing = set(plume_ids.values()) - set(outlines)
    if missing:
        raise RuntimeError(f"no published outline found for {sorted(missing)}")
    return outlines


def _inversion_validity_fraction(result: DetectionResult) -> float:
    """Fraction of masked pixels whose reported ΔΩ is beyond the forward model's
    validity range (|ΔΩ| ≥ ``MBSP_VALIDITY_DELTA_OMEGA``) — decoupled from the LUT
    grid edge (fix 3) so the guard survives the v5 grid extension."""
    in_mask = result.delta_omega[result.plume.mask]
    if in_mask.size == 0:
        return 0.0
    return float(np.mean(np.abs(in_mask) >= MBSP_VALIDITY_DELTA_OMEGA))


def run_event(
    event: dict[str, object],
    *,
    outline: list[list[tuple[float, float]]] | None = None,
    config: str = "lab",
) -> dict[str, object]:
    """Run one event through ``analyze``; return a per-event result row.

    Excludes (with a reason) on ``no_plume``, an out-of-validity mask, a non-finite Q, a
    mask that is not on the published plume, or any exception — never raises, so one bad
    scene can't sink the whole regression.
    """
    lon, lat = event["source_lonlat"]  # type: ignore[misc]
    if config == "lab":
        bbox, method, reference = lab_box(lon, lat), "mbmp", None
    else:
        bbox = BBox(*event["bbox"])  # type: ignore[misc]
        method, reference = str(event["method"]), event.get("reference_scene_id")
    row: dict[str, object] = {
        "id": event["id"],
        "source": source_key(event),
        "region": event["region"],
        **({"group": event["group"]} if "group" in event else {}),
        "method": method,
        "published_q_t_h": event["published_q_t_h"],
        "published_sigma_t_h": event["published_sigma_t_h"],
        "target_scene_id": event["target_scene_id"],
        "reference_scene_id": reference,
        "q_ours_t_h": None,
        "sigma_ours_t_h": None,
        "invalid_fraction": None,
        "flags": [],
        "excluded": True,
        "exclusion_reason": None,
    }
    try:
        result = analyze(
            bbox,
            str(event["target_scene_id"]),
            reference_scene_id=str(reference) if reference else None,
            reference_mode="composite" if config == "lab" else "single",
            method=method,
            source_lonlat=(lon, lat),
            mc=_MC,
        )
    except Exception as exc:
        row["exclusion_reason"] = f"{_FAILED}: {exc}"
        return row
    row["flags"] = list(result.flags)
    row["reference_mode"] = result.reference_mode
    # How far the quantified mask is from the catalogued source (m) — a Q from a blob
    # kilometres away is not that source's rate (Korpezhe correction, 2026-11-14).
    row["source_distance_m"] = (
        round(result.source_distance_m, 1) if result.source_distance_m is not None else None
    )
    # The days that were used: a later run on others is not a like-for-like comparison.
    row["reference_members"] = [m.scene_id for m in result.reference_members] or (
        [result.reference.scene_id] if result.reference is not None else []
    )
    row["composite_amf_spread"] = round(result.composite_amf_spread, 4)
    q = result.emission.q_kg_h / 1000.0
    if "no_plume" in result.flags or not np.isfinite(q):
        row["exclusion_reason"] = "no_plume" if "no_plume" in result.flags else "non_finite_q"
        return row
    row["mask_px"] = int(result.plume.n_pixels)
    frac = _inversion_validity_fraction(result)
    row["invalid_fraction"] = round(frac, 4)
    if frac > _INVALID_FRACTION_MAX:
        row["q_out_of_range_t_h"] = round(float(q), 4)
        row["exclusion_reason"] = f"excluded_inversion_validity (frac={frac:.2f})"
        return row
    if outline is not None:
        inside, covered = outline_overlap(result.plume.mask, result.grid, outline)
        row["mask_in_outline"] = round(inside, 4)
        row["outline_covered"] = round(covered, 4)
        on_plume = inside > 0.0
    else:
        on_plume = result.plume.source_hit is True
    if not on_plume:
        row["q_off_plume_t_h"] = round(float(q), 4)
        row["exclusion_reason"] = "not_detected (the mask is not on the published plume)"
        return row
    row["q_ours_t_h"] = round(float(q), 4)
    row["sigma_ours_t_h"] = round(float(result.emission.q_sigma_kg_h / 1000.0), 4)
    row["excluded"] = False
    published_wind = event.get("published_wind_ms")
    if published_wind is not None:
        # The rate is proportional to U_eff, so the wind can be exchanged afterwards.
        ours_u_eff = u_eff_ms(result.wind.speed_ms)
        published_u_eff = u_eff_ms(float(published_wind))  # type: ignore[arg-type]
        row["q_with_published_wind_t_h"] = round(float(q) * published_u_eff / ours_u_eff, 4)
    return row


def run_harness(
    config: str = "lab", *, events_path: Path = _EVENTS_PATH, offline: bool = False
) -> dict[str, object]:
    cache = EarthEngineCache(_CACHE_DIR, offline=offline)
    cache.install()
    lut = load_lut()
    events = _load_events(events_path)
    if config == "pinned":
        events = [e for e in events if "bbox" in e]
    outlines = load_outlines(events, offline=offline)
    done = 0

    def run(event: dict[str, object]) -> dict[str, object]:
        nonlocal done
        row = run_event(event, outline=outlines.get(str(event["id"])), config=config)
        done += 1
        print(f"  {done}/{len(events)}", end="\r", file=sys.stderr, flush=True)
        return row

    with ThreadPoolExecutor(_WORKERS) as pool:
        rows = list(pool.map(run, events))
    print(f"\n{cache.downloaded} answers fetched from Earth Engine", file=sys.stderr)
    if cache.missed:
        # run_event turns any error into an exclusion and analyze replaces some (the wind), so
        # the gap is counted in the cache: an event must not drop out because a file is missing.
        raise CacheMissError(
            f"{cache.missed} answers are not in {cache.folder} or cannot be read; "
            "run once without --offline"
        )
    return {
        "schema": 2,
        "events_file": events_path.name,
        "config": config,
        "lut_version": lut.version,
        "algo_version": ALGO_VERSION,
        "mc_seed": _MC.seed,
        "mc_n": _MC.n,
        "outlines_sha256": (
            hashlib.sha256(_OUTLINES_PATH.read_bytes()).hexdigest() if outlines else None
        ),
        "git_hash": _git_hash(),
        "run_utc": datetime.now(UTC).isoformat(),
        "events": rows,
        **summary(rows),
    }


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Everything that is computed from the rows, so a test can compute it again.

    Where the event file names groups (kinds of truth), each group is also summed up alone.
    """
    out = {"aggregates": _aggregates_of(rows), "rate_classes": rate_classes(rows)}
    names = sorted({str(r["group"]) for r in rows if r.get("group")})
    if names:
        out["groups"] = {
            name: _aggregates_of([r for r in rows if r.get("group") == name]) for name in names
        }
    return out


def _aggregates_of(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The aggregates over the events found, without those published below the lowest class."""
    found = [r for r in rows if not r["excluded"] and r["published_q_t_h"] >= RATE_CLASSES[0]]
    if len(found) < 3:  # no slope, rank or interval worth a number
        return {"n_quantified": len(found)}
    ours = [float(r["q_ours_t_h"]) for r in found]
    published = [float(r["published_q_t_h"]) for r in found]
    sources = [str(r["source"]) for r in found]
    sigmas = [r["published_sigma_t_h"] for r in found]
    agg = aggregates(
        ours,
        published,
        sources=sources,
        sigma_ours=[float(r["sigma_ours_t_h"]) for r in found],
        # A metered rate may come without a sigma; then there is no combined one.
        sigma_pub=None if None in sigmas else [float(x) for x in sigmas],
    )
    wind = [r for r in found if r.get("q_with_published_wind_t_h") is not None]
    if wind:
        swapped = [float(r["q_with_published_wind_t_h"]) for r in wind]
        same = [float(r["published_q_t_h"]) for r in wind]
        agg["with_published_wind"] = {
            "n": len(wind),
            "median_ratio": median_ratio(np.asarray(swapped), np.asarray(same)),
            "log_scatter": log_scatter(np.asarray(swapped), np.asarray(same)),
        }
    return agg


def _print_table(baseline: dict[str, Any]) -> None:
    print(
        f"LUT v{baseline['lut_version']}  ALGO {baseline['algo_version']}  "
        f"config={baseline['config']}  seed={baseline['mc_seed']}  n={baseline['mc_n']}  "
        f"git={baseline['git_hash']}"
    )
    print(f"{'id':<34}{'pub':>7}{'ours':>9}{'σ':>8}{'src→mask':>10}   note")
    print("-" * 100)
    for r in baseline["events"]:
        if r["excluded"]:
            print(
                f"{r['id']:<34}{r['published_q_t_h']:>7.1f}{'—':>9}{'—':>8}{'—':>10}   "
                f"EXCLUDED: {r['exclusion_reason']}"
            )
        else:
            dist = r.get("source_distance_m")
            dist_s = f"{dist:>8.0f} m" if dist is not None else f"{'—':>10}"
            print(
                f"{r['id']:<34}{r['published_q_t_h']:>7.1f}{r['q_ours_t_h']:>9.2f}"
                f"{r['sigma_ours_t_h']:>8.2f}{dist_s}   {','.join(r['flags']) or 'ok'}"
            )
    print("-" * 100)
    for name, classes in baseline["rate_classes"].items():
        cells = []
        for c in classes:
            span = (
                f"{c['from_t_h']:.0f}-{c['to_t_h']:.0f}" if c["to_t_h"] else f"≥{c['from_t_h']:.0f}"
            )
            count = f"{c['n_found']}/{c['n_events']}" if "n_events" in c else f"{c['n_found']}"
            ratio = "—" if c["median_ratio"] is None else f"{c['median_ratio']:.2f}"
            cells.append(f"{span} t/h: {ratio} ({count})")
        print(f"ours/published by {name:<15}" + "   ".join(cells))
    _print_aggregates(baseline["aggregates"])
    for name, group in baseline.get("groups", {}).items():
        print(f"{name}:")
        _print_aggregates(group)


def _print_aggregates(values: dict[str, Any]) -> None:
    for key, value in values.items():
        if isinstance(value, dict):
            shown = ", ".join(f"{k} {v:.3g}" for k, v in value.items())
        elif isinstance(value, (tuple, list)):
            shown = " to ".join(f"{v:.3f}" for v in value)
        else:
            shown = f"{value}" if isinstance(value, int) else f"{value:.3f}"
        print(f"  {key:<34}{shown}")


def _baseline_path(version: str) -> Path:
    return _REPO_ROOT / "scripts" / "data" / f"calibration_baseline_v{version}.json"


def _failed(rows: list[dict[str, Any]]) -> list[str]:
    return [f"{r['id']}: {r['exclusion_reason']}" for r in rows if _is_failed(r)]


def _is_failed(row: dict[str, Any]) -> bool:
    return str(row["exclusion_reason"]).startswith(_FAILED)


def compare(committed: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """What differs from a committed baseline, and whether the input was the same."""
    lines = [
        f"  {key}: {committed[key]} in the baseline, {now[key]} now"
        for key in ("events_file", "config", "lut_version", "algo_version", "outlines_sha256")
        # Older baselines don't say all of these.
        if key in committed and committed[key] != now.get(key)
    ]
    for key in ("slope_through_origin", "median_ratio", "log_scatter", "theil_sen_slope"):
        old, new = committed["aggregates"].get(key), now["aggregates"].get(key)
        if old is None or new is None:
            lines.append(f"  {key:<24} too few events to compare")
        else:
            lines.append(f"  {key:<24} baseline={old:.4f}  now={new:.4f}  Δ={new - old:+.4f}")
    before = {r["id"]: r for r in committed["events"]}
    for r in now["events"]:
        old_row = before.pop(r["id"], None)
        if old_row is None:
            lines.append(f"  {r['id']}: not in the baseline")
        elif changes := _changes(old_row, r):
            lines.append(f"  {r['id']}: {'; '.join(changes)}")
    lines += [f"  {name}: only in the baseline" for name in before]
    return lines


def _changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    changes = []
    if old["q_ours_t_h"] != new["q_ours_t_h"]:
        q_old, q_new = (
            "not counted" if r["q_ours_t_h"] is None else f"{r['q_ours_t_h']} t/h"
            for r in (old, new)
        )
        changes.append(f"{q_old} → {q_new}")
    for key in ("sigma_ours_t_h", "mask_px", "flags", "exclusion_reason"):
        # mask_px is new in v5.5.
        if key in old and old[key] != new.get(key):
            changes.append(f"{key} {old[key]} → {new.get(key)}")
    # Baselines before v5.5 name the members of a composite only.
    days_old, days_new = old.get("reference_members"), new.get("reference_members")
    if days_old and days_new and set(days_old) != set(days_new):
        changes.append("other reference days")
    return changes


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--freeze-as",
        default=None,
        metavar="VERSION",
        help="write the run as calibration_baseline_v<VERSION>.json; never over an existing one",
    )
    group.add_argument(
        "--compare", default=None, metavar="VERSION", help="diff the run against that baseline"
    )
    parser.add_argument("--config", choices=["lab", "pinned"], default="lab")
    parser.add_argument("--events", type=Path, default=_EVENTS_PATH, help="another event file")
    parser.add_argument(
        "--offline", action="store_true", help="use the cache only, and fail where it has a gap"
    )
    args = parser.parse_args()

    path = _baseline_path(args.freeze_as or args.compare or "")
    if args.freeze_as and path.exists():
        print(f"refusing to write over {path.name}: baselines are append-only.")
        return 1
    if args.compare and not path.exists():
        print(f"no committed baseline {path.name}")
        return 1

    run = run_harness(args.config, events_path=args.events, offline=args.offline)
    _print_table(run)
    failed = _failed(run["events"])  # type: ignore[arg-type]
    if failed:
        print(f"\nFAIL: {len(failed)} events could not be analysed:")
        print("\n".join(f"  {line}" for line in failed))

    if args.freeze_as:
        if failed:
            print("no baseline written: these events would be missing from it.")
            return 1
        n = run["aggregates"]["n_quantified"]  # type: ignore[index]
        if n < _MIN_QUANTIFIED:
            print(f"\nFAIL: only {n} events quantified (need ≥ {_MIN_QUANTIFIED})")
            return 1
        with open(path, "w") as fh:
            json.dump(run, fh, indent=2)
            fh.write("\n")
        print(f"\nfroze baseline → {path.relative_to(_REPO_ROOT)}")
    elif args.compare:
        committed = json.loads(path.read_text())
        print(f"\ncompare vs {path.name} (git {committed['git_hash']}):")
        print("\n".join(compare(committed, run)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
