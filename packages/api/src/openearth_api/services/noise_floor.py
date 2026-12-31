"""Per-site empirical noise floor (Tier 1 fix 1 + fix 9b).

Loads the packaged ``noise_floor_v4.json`` (frozen by ``scripts/noise_floor.py``) and
resolves the floor of a site: the median Q this pipeline retrieves from plume-free scene
pairs there, or a pooled global floor for unknown/custom sites. Context shown before a run.
Never a verdict on a result: on UNEP's images most real plumes lie below it (methods §8.8).
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any

# v4 (ALGO 9): re-frozen because the automatic reference choice now rejects clouded and
# incomplete scenes (v1 to v3 kept for lineage). Bump in lockstep with a
# scripts/noise_floor.py --freeze rerun.
_FLOOR_FILENAME = "noise_floor_v4.json"


@lru_cache(maxsize=4)
def _load_floor_cached(path_str: str | None) -> dict[str, Any]:
    if path_str is None:
        resource = files("openearth_api").joinpath("data", _FLOOR_FILENAME)
        try:
            text = resource.read_text()
        except (FileNotFoundError, OSError):
            return {}  # not frozen yet → no floor context (graceful)
        return json.loads(text)
    try:
        return json.loads(Path(path_str).read_text())
    except (FileNotFoundError, OSError):
        return {}


def load_floor(path: Path | None = None) -> dict[str, Any]:
    """Load the noise floor (cached). *path* defaults to the packaged JSON;
    returns ``{}`` when the floor has not been frozen yet."""
    return _load_floor_cached(str(path) if path is not None else None)


def resolve_floor(floor: dict[str, Any], site_name: str | None) -> tuple[float | None, str | None]:
    """``(floor_kg_h, floor_source)``: the site's own floor, else the pooled global one."""
    sites = floor.get("sites", {}) if floor else {}
    site_entry = sites.get(site_name) if site_name is not None else None
    site_floor = site_entry.get("floor_kg_h") if isinstance(site_entry, dict) else None
    if site_floor is not None:
        return float(site_floor), "site"
    global_floor = (floor.get("global", {}) or {}).get("floor_kg_h") if floor else None
    return (float(global_floor), "global") if global_floor is not None else (None, None)
