"""Timelapse preflight: how many scenes each frame window would find."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException

from openearth.catalog import get_product
from openearth.geometry import BBox
from openearth.timelapse import frame_windows, native_max_dim
from openearth_api.cache import cache_key, recipe_key_part, roi_key_part
from openearth_api.schemas import PreflightOut, PreflightRequest, PreflightWindowOut
from openearth_api.services.tiles import require_single_window, resolve_catalog

if TYPE_CHECKING:
    import diskcache

    from openearth.geometry import PolygonROI
    from openearth.timelapse import FrameWindow


def _dataset_has_product(dataset_id: str, key: str) -> bool:
    try:
        get_product(dataset_id, key)
        return True
    except KeyError:
        return False


def _landsat_advisory(
    dataset: str,
    used: str,
    count: int,
    roi: BBox | PolygonROI,
    window: FrameWindow,
) -> str | None:
    """SLC-off wedge warning for a thin Landsat window (best-effort).

    Only windows that could actually be all-SLC-off pay for the metadata probe:
    the primary Landsat source supplied 1–2 scenes and the window reaches past
    the 2003 SLC failure. One aggregate ``getInfo``; any EE failure degrades to
    "no advisory" — the probe must never break the availability strip.
    """
    from openearth.ee.client import ee_call
    from openearth.providers.landsat import (
        MIN_SLC_OFF_COMPOSITE_SCENES,
        SLC_OFF_DATE,
        advisory_from_metadata,
        scene_metadata,
    )

    if dataset != "landsat" or used != "landsat":
        return None
    if count == 0 or count >= MIN_SLC_OFF_COMPOSITE_SCENES:
        return None
    if window.end <= SLC_OFF_DATE:
        return None
    try:
        info = ee_call(scene_metadata(roi, window.start, window.end_exclusive).getInfo)
    except Exception:  # the advisory is a nicety — it must never 500 the strip
        return None
    return advisory_from_metadata(info)


def preflight(req: PreflightRequest, cache: diskcache.Cache) -> PreflightOut:
    """Per-window availability strip (decision 11): scene counts + the native limit.

    Collection aggregates only (``size()`` per window over the source ladder) — no
    pixel stats — so it answers in seconds and is briefly cached. Scene-level cloud
    metadata (``mean_cloud``) is not populated in this pass (it needs per-source raw
    -collection property plumbing); the strip's load-bearing signal is scene
    presence / empty spans, which is fully delivered.
    """
    from openearth.ee.client import ee_call
    from openearth.providers import get_collection

    dataset_spec, product_spec = resolve_catalog(req.dataset, req.product)  # 404 / 422 builder
    require_single_window(product_spec)
    roi = req.roi.to_domain()
    bbox = roi if isinstance(roi, BBox) else roi.bounds
    try:
        windows = frame_windows(
            req.dates.start,
            req.dates.end,
            mode=req.step.mode,
            interval_days=req.step.interval_days,
            window_days=req.step.window_days,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    key = cache_key(
        "timelapse_preflight_v2",  # v2: counts include each window's last day
        dataset=req.dataset,
        product=req.product,
        roi=roi_key_part(roi),
        start=req.dates.start.isoformat(),
        end=req.dates.end.isoformat(),
        step=req.step.model_dump(),
        fallback=req.fallback_source,
        **recipe_key_part(dataset_spec, product_spec),
    )
    cached = cache.get(key)
    if cached is not None:
        return PreflightOut.model_validate(cached)

    sources = [req.dataset]
    if req.fallback_source and req.dataset != "hls" and _dataset_has_product("hls", req.product):
        sources.append("hls")

    out_windows: list[PreflightWindowOut] = []
    empty = 0
    errored = False
    for window in windows:
        count, used = 0, req.dataset
        for src in sources:
            try:
                n = int(
                    ee_call(
                        get_collection(req.product, roi, window.start, window.end_exclusive, src)
                        .size()
                        .getInfo
                    )
                    or 0
                )
            except Exception:  # a broken window is "no data here", not a 500
                n = 0
                errored = True
            if n > 0:
                count, used = n, src
                break
        if count == 0:
            empty += 1
        out_windows.append(
            PreflightWindowOut(
                start=window.start,
                end=window.end,
                label=window.label,
                scene_count=count,
                mean_cloud=None,
                source=used,
                advisory=_landsat_advisory(req.dataset, used, count, roi, window),
            )
        )

    out = PreflightOut(
        windows=out_windows,
        frame_count=len(windows) - empty,
        empty_count=empty,
        native_max_dim=native_max_dim(bbox, req.dataset),
    )
    if not errored:  # an EE hiccup must not read as "no scenes" for six hours
        cache.set(key, out.model_dump(mode="json"), expire=6 * 3600)
    return out
