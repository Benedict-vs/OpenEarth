"""Per-site empirical noise floor (Tier 1 fix 1 + fix 9b).

Loads the packaged floors (frozen by ``scripts/noise_floor.py``), one per kind of reference,
and resolves the floor of a site: the median Q this pipeline retrieves with that kind of
reference from plume-free scenes there, or a pooled global floor for unknown/custom sites.
Context shown before a run. Never a verdict on a result: on UNEP's images most real plumes that
we find lie below it (methods §8.8).
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

ReferenceMode = Literal["single", "composite"]

# v4 (ALGO 9): one reference scene, chosen automatically (v1 to v3 kept for lineage).
# v6 (ALGO 17): the same targets with the composite reference, without the days that fail the
# pixel check (v5: with them). Bump in lockstep with a scripts/noise_floor.py --freeze rerun.
_FLOOR_FILENAMES: dict[ReferenceMode, str] = {
    "single": "noise_floor_v4.json",
    "composite": "noise_floor_v6.json",
}


@lru_cache(maxsize=4)
def _load_floor_cached(reference_mode: ReferenceMode, path_str: str | None) -> dict[str, Any]:
    if path_str is None:
        resource = files("openearth_api").joinpath("data", _FLOOR_FILENAMES[reference_mode])
        try:
            text = resource.read_text()
        except (FileNotFoundError, OSError):
            return {}  # not frozen yet → no floor context (graceful)
        return json.loads(text)
    try:
        return json.loads(Path(path_str).read_text())
    except (FileNotFoundError, OSError):
        return {}


def load_floor(reference_mode: ReferenceMode, path: Path | None = None) -> dict[str, Any]:
    """Load the noise floor for *reference_mode* (cached). *path* defaults to the packaged
    JSON; returns ``{}`` when the floor has not been frozen yet."""
    return _load_floor_cached(reference_mode, str(path) if path is not None else None)


def resolve_floor(floor: dict[str, Any], site_name: str | None) -> tuple[float | None, str | None]:
    """``(floor_kg_h, floor_source)``: the site's own floor, else the pooled global one."""
    sites = floor.get("sites", {}) if floor else {}
    site_entry = sites.get(site_name) if site_name is not None else None
    site_floor = site_entry.get("floor_kg_h") if isinstance(site_entry, dict) else None
    if site_floor is not None:
        return float(site_floor), "site"
    global_floor = (floor.get("global", {}) or {}).get("floor_kg_h") if floor else None
    return (float(global_floor), "global") if global_floor is not None else (None, None)
