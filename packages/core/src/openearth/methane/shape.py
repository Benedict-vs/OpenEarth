"""A plume-shaped test at a known source, and the weakest plume it could have seen.

The mask rule (``plume.py``) looks at pixels one by one. This test asks instead whether the
field downwind of a given source, taken together, looks more like a plume than the same
template does elsewhere in the scene. It gives no mask and no rate, and the Lab does not show
its verdict: as a hint it was not reliable enough (methods §8.5). What the Lab does show is the
rate at which simulated plumes would pass it in this scene.

Pure numpy/scipy; the numbers below were set on UNEP-IMEO scenes and synthetic plumes.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray
from scipy.signal import fftconvolve

from openearth.methane.plume import robust_sigma

# The cut the visible rates below are defined with. Nothing in the app acts on it.
SHAPE_SCORE_MIN = 5.0

_DIRECTIONS = 16
_LENGTHS_PX = (12, 30)  # e-folding length: 240 m and 600 m
_WIND_CONE_RAD = np.radians(68.0)  # hourly reanalysis wind is often this far off
_SOURCE_WINDOW_PX = 3  # the same ±60 m the mask rule allows
_EDGE_PX = 15  # templates hang over the chip's edge there
_MIN_SEEN = 0.5  # share with data, over the chip and within 300 m of the source, to judge at all
_CLIP = (-3.0, 4.0)  # one very bright or dark object must not decide

# Rate over (template noise · U10) at which 50 % and 90 % of simulated plumes pass the test:
# 1500 S2CH4 plumes of 3-40 t/h added to 250 plume-free UNEP scenes, U10 2.7-3.8 m/s.
_Q50_PER_NOISE_WIND = 3.22
_Q90_PER_NOISE_WIND = 6.36
_MIN_WIND_MS = 1.0  # below this the scaling with wind has no meaning
_MAX_WIND_MS = 6.0  # above it only 1 of 6 real plumes over the upper rate was found


@dataclass(frozen=True)
class ShapeEvidence:
    """Result of the test at one source."""

    score: float  # σ above the same template over the scene
    # Rate at which half / nine in ten simulated plumes would pass here. Real plumes do
    # worse: about 8 in 10 above the upper one. None in wind too strong for the scaling and,
    # set by the caller, over blind ground.
    q50_t_h: float | None
    q90_t_h: float | None

    @property
    def plume_like(self) -> bool:
        return self.score >= SHAPE_SCORE_MIN


@lru_cache(maxsize=1)
def _templates() -> list[tuple[float, NDArray[np.float64]]]:
    """``(direction, kernel)``: a widening, fading plume minus the ground beside it."""
    out = []
    for length in _LENGTHS_PX:
        half = int(length * 1.6) + 8
        y, x = np.mgrid[-half : half + 1, -half : half + 1].astype(float)
        for i in range(_DIRECTIONS):
            theta = 2.0 * np.pi * i / _DIRECTIONS
            along = x * np.cos(theta) + y * np.sin(theta)
            across = -x * np.sin(theta) + y * np.cos(theta)
            width = 1.5 + 0.18 * np.clip(along, 0.0, None)
            upwind = np.where(along < 0, np.exp(-0.5 * (along / 1.5) ** 2), 1.0)
            core = np.exp(-0.5 * (across / width) ** 2) * upwind
            core *= np.exp(-np.clip(along, 0.0, None) / length)
            core[along > 1.6 * length] = 0.0
            beside = (np.abs(across) > 2.5 * width) & (np.abs(across) < 4.0 * width)
            beside &= (along > -3) & (along < 1.6 * length)
            kernel = core / core.sum() - beside / beside.sum()
            out.append((theta, kernel / np.sqrt((kernel**2).sum())))
    return out


def shape_evidence(
    field: NDArray[np.float64],
    source_rc: tuple[int, int],
    u_ms: float,
    v_ms: float,
) -> ShapeEvidence | None:
    """Test *field* (MBMP ΔΩ, north up, 20 m) at the source.

    *u_ms*/*v_ms* is the 10 m wind (toward east/north). ``None`` where there is nothing to
    compare with: a field without spread, a very small chip, too little
    data around the source, or less than half of the chip with data.
    """
    sigma = robust_sigma(field)
    if not sigma > 0.0 or min(field.shape) < 6 * _EDGE_PX:
        return None
    seen = np.isfinite(field)
    snr = np.clip((field - np.nanmedian(field)) / sigma, *_CLIP)
    snr = np.where(seen, snr, 0.0)
    downwind = np.arctan2(-v_ms, u_ms)  # rows grow southward
    row, col = source_rc
    at_source = (
        slice(max(0, row - _SOURCE_WINDOW_PX), row + _SOURCE_WINDOW_PX + 1),
        slice(max(0, col - _SOURCE_WINDOW_PX), col + _SOURCE_WINDOW_PX + 1),
    )
    # Missing pixels are 0 in *snr*. Counted as scene they would shrink its spread, and with
    # a third of the chip missing plain noise would pass.
    inner = (slice(_EDGE_PX, -_EDGE_PX), slice(_EDGE_PX, -_EDGE_PX))
    # The wider window at the source lets a masked flare pass.
    around = (
        slice(max(0, row - _EDGE_PX), row + _EDGE_PX + 1),
        slice(max(0, col - _EDGE_PX), col + _EDGE_PX + 1),
    )
    if min(seen[around].mean(), seen[inner].mean()) < _MIN_SEEN:
        return None
    score = -np.inf
    spreads = []
    for theta, kernel in _templates():
        if abs((theta - downwind + np.pi) % (2.0 * np.pi) - np.pi) > _WIND_CONE_RAD:
            continue
        response = fftconvolve(snr, kernel[::-1, ::-1], mode="same")
        scene = response[inner][seen[inner]]
        centre = float(np.median(scene))
        spread = 1.4826 * float(np.median(np.abs(scene - centre)))
        if not spread > 0.0:
            return None
        score = max(score, float((response[at_source].max() - centre) / spread))
        spreads.append(spread * sigma)
    # A plume's column falls with wind speed, the scene's noise stays: Q ∝ noise · U10.
    wind_ms = float(np.hypot(u_ms, v_ms))
    if wind_ms > _MAX_WIND_MS:
        return ShapeEvidence(score, None, None)
    scale = float(np.median(spreads)) * max(wind_ms, _MIN_WIND_MS)
    return ShapeEvidence(score, _Q50_PER_NOISE_WIND * scale, _Q90_PER_NOISE_WIND * scale)
