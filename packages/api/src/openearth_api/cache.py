"""One cache tier: diskcache at ``{data_dir}/cache/``.

Keys are sha256 hashes of canonical JSON so that logically identical
requests (dict order, float noise beyond 5 dp in the ROI) hit the same
entry. ``ALGO_VERSION`` is baked into every key — bump it whenever the
science behind a cached artifact changes, and stale entries simply stop
being found.

Tile URLs are deliberately never cached (they expire ~4 h after minting);
thumbnails and other derived artifacts are.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import diskcache

from openearth.catalog import DATASETS
from openearth.geometry import BBox, PolygonROI

if TYPE_CHECKING:
    from openearth.catalog.models import DatasetSpec, ProductSpec
    from openearth.geometry import ROI
    from openearth.settings import Settings

# Bump when cached artifact semantics change (rendering math, defaults, …).
# 2: CH4 LUT v2 (Curtis–Godson effective T/p) changed methane ΔΩ/ΔXCH4 outputs.
# 4: plume footprint thresholded on the frozen mask-LUT ΔΩ (invariant to reporting-LUT swaps).
# 5: CH4 LUT v4 (interfering H2O/CO2 + TSIS-1 solar weighting) changed methane ΔΩ/ΔXCH4 outputs.
# 6: LUT v5 (ΔΩ grid to 6.0) + median-centered plume masks moved masks + columns (Phase 7 Stage 2).
# 7: retrieval-robustness bundle (Phase 9) — analyze opts into robust-σ refit + NHI flare
#    exclusion, shifting every ΔR calibration (and thus ΔΩ/IME/masks) slightly.
# 8: source anchoring — plumes cut from their source by the opening are linked back, the
#    k-sweep stays on the object the reported mask shows, and the source pixel is the
#    containing one.
# 9: the automatic reference choice looks at the pixels and passes over a scene that is
#    clouded here or does not cover the chip; sparse_chip counts the zeros outside a swath.
# 10: flag blind_ground (no change to masks or rates).
# 11: plume-shaped test at the source: flag possible_plume, visible rate (no change to masks
#    or rates).
# 12: the opt-in composite reference takes the median of the B12/B11 ratio instead of each
#    band's own (single-reference results do not change).
# 13: flag possible_plume removed (no change to masks or rates).
# 15: the automatic reference is the composite (an explicit reference_mode gives the same
#    result as before).
# 16: only the flags that held up on UNEP's images are left (methods §8.8; no change
#    to masks or rates).
# 17: a composite reference leaves out the days that fail the pixel check, and gives way to a
#    single day when fewer than three are left (methods §8.9).
# 18: Sentinel-2C is analysed (methods §8.11; no change to masks or rates of 2A and 2B).
# 19: at a given source, the source test decides whether there is a plume, and draws and
#    measures it on its own signal (methods §8.12). Nothing changes without a source.
# 20: a rate at a given source has a range that depends on it (methods §8.13; no change to masks
#    or rates).
ALGO_VERSION = 20

# Open-ended date ranges keep collecting new scenes upstream; closed
# historical ranges are immutable.
OPEN_ENDED_TTL_SECONDS = 6 * 3600

_ROI_NDIGITS = 5


def make_cache(settings: Settings) -> diskcache.Cache:
    """Open (creating if needed) the single on-disk cache."""
    return diskcache.Cache(str(settings.data_dir / "cache"))


def roi_key_part(roi: ROI | None) -> dict[str, Any] | None:
    """Canonical, JSON-able ROI representation rounded to 5 dp (~1 m)."""
    if roi is None:
        return None
    if isinstance(roi, BBox):
        rounded = roi.rounded(_ROI_NDIGITS)
        return {"kind": "bbox", "bounds": rounded.as_tuple()}
    if isinstance(roi, PolygonROI):
        return {
            "kind": "polygon",
            "ring": [(round(lon, _ROI_NDIGITS), round(lat, _ROI_NDIGITS)) for lon, lat in roi.ring],
        }
    raise TypeError(f"Unsupported ROI type: {type(roi).__name__}")


def recipe_key_part(dataset: DatasetSpec, product: ProductSpec) -> dict[str, Any]:
    """Key parts pinning a USER dataset's pixel recipe (``**``-splat into ``cache_key``).

    A TOML dataset can be deleted and re-added with the same id but a different
    expression/scale, and no ``ALGO_VERSION`` bump covers that — without this an
    edited spec replays stale cached values. Builtins return ``{}`` so their keys
    stay byte-stable (their changes are versioned by ``ALGO_VERSION``).
    """
    if dataset.id in DATASETS:
        return {}
    return {"recipe": {"collection_id": dataset.collection_id, **dataclasses.asdict(product)}}


def cache_key(op: str, **parts: Any) -> str:
    """sha256 of canonical JSON over *op*, *parts*, and ``ALGO_VERSION``."""
    payload = {"op": op, "algo_version": ALGO_VERSION, **parts}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def ttl_for(end_date: str | date) -> int | None:
    """Cache TTL for a query ending at *end_date*.

    ``None`` (never expire) for closed historical ranges; a short TTL when
    the range reaches into the present and new scenes may still arrive.
    """
    end = datetime.fromisoformat(end_date).date() if isinstance(end_date, str) else end_date
    today = datetime.now(tz=UTC).date()
    return None if end < today else OPEN_ENDED_TTL_SECONDS
