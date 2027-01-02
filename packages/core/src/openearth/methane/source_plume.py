"""Is there a plume at a known source? A cleaner signal, a plume-shaped test, and its outline.

The mask rule (``plume.py``) judges pixels one by one, so a faint plume stays scattered pixels
and a large patch of changed ground becomes a large plume. With a known source and the wind
there is more to go by:

1. :func:`clean_signal` predicts B12 of the target day from the bands methane does not touch
   and from every reference day, and keeps what is darker than predicted.
2. :func:`find_source_plume` asks whether that signal, downwind of the source, looks like a
   plume, and more so than across or against the wind.
3. :func:`outline_source_plume` draws the outline, only where such a plume can be.

Pure numpy/scipy. The numbers below were set on UNEP-IMEO scenes (methods §8.12).
"""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from openearth.methane.flare import nhi_hot_mask
from openearth.methane.plume import PlumeMask, pixel_area_m2, robust_sigma

if TYPE_CHECKING:
    from openearth.ee.pixels import GridSpec
    from openearth.methane.retrieval import RetrievalChip

# Score from which the signal at the source counts as a plume. Less is enough where the mask
# rule, which looks at the image in another way, marks the source too.
SOURCE_SCORE_MIN = 4.0
SOURCE_SCORE_MIN_MARKED = 3.0

# ── The signal ──
# The fit and the test see 5 km around the source, whatever the size of the chip: ground
# further away says little about the ground here.
_WINDOW_HALF_PX = 125
_BANDS = ("B11", "B12", "B4", "B3", "B2", "B8A")
_B11, _B12 = 0, 1
_MIN_REFLECTANCE = 1e-3  # below it a logarithm is noise
_MIN_FIT_PX = 500
_FIT_ROUNDS = 4
_FIT_CUT_SIGMA = 2.5  # a plume must not teach the fit that it is ground
_RIDGE = 1e-6  # only keeps near-identical reference days solvable
# The glow of a lit flare on a reference day reads as gas on the target day. Radius in pixels:
# 2 + 4·√(summed B12 above what B11 explains), at most 25.
_HALO_PX = (2.0, 4.0, 25.0)
_HALO_B11_SHARE = 2.5
# Noise level by place, so that rough ground does not count as signal: mean |signal| in a
# 1.3 km window, never below half the scene's.
_NOISE_WINDOW_PX = 65
_NOISE_CLIP_SIGMA = 4.0
_NOISE_FLOOR = 0.5
_SIGMA_PER_MEAN_ABS = 1.2533  # of a normal distribution

# ── The templates: a widening, fading plume minus the ground beside it ──
_DIRECTIONS = 16
_WIDTHS = ((1.2, 0.06), (1.5, 0.18))  # px at the source, and growth per px downwind
_LENGTHS_PX = (10, 25, 50)  # e-folding length: 200 m, 500 m, 1 km
_REACH = 1.6  # a template ends at this many e-folding lengths
_CLIP = (-3.0, 4.0)  # one very bright or dark object must not decide
_SOURCE_WINDOW_PX = 3  # the same ±60 m the mask rule allows
_EDGE_PX = 12  # templates hang over the edge there
_NEAR_PX = 15
_MIN_SEEN = 0.5  # share with data within 300 m of the source, to judge at all
# The hourly reanalysis wind is often far off. A direction costs 0.7 σ at 60° and more beyond.
_DOWNWIND_MAX = np.radians(100.0)
_TURN_UNIT = np.radians(60.0)
_TURN_COST = 0.7
# Below this speed (m/s) the direction means less and less: turns count by speed / this.
_CALM_MS = 2.0
# A flare or a shore answers in every direction: half of the best answer across or against the
# wind is taken off. A new road along the wind, or one round dark patch, still passes (§8.12).
_ASIDE_MIN = np.radians(60.0)
_ASIDE_SHARE = 0.5

# ── The outline ──
_OUTLINE_SMOOTH_PX = 1.5
_OUTLINE_REACH = 2.5  # e-folding lengths of the winning template
_OUTLINE_WIDTH = 3.0  # template widths to either side
# The best template of a strong plume is often a short one, for its bright head. What hangs
# together with the source is therefore followed further, to the edge of the window.
_FOLLOW_REACH_PX = 125
_FOLLOW_WIDTH = (1.5, 0.18)
_CONNECTIVITY_8 = np.ones((3, 3), dtype=bool)


@dataclass(frozen=True)
class SourcePlume:
    """Result of the test at one source, with what the outline needs."""

    score: float
    direction: float  # of the best template, radians from +column toward +row
    length_px: int
    width: tuple[float, float]
    start: tuple[int, int]  # where the best template starts, in the window
    window: tuple[slice, slice]  # the part of the chip that was judged
    source: tuple[int, int]  # the source, in the window
    snr: NDArray[np.float64]  # the signal over its local noise, in the window

    def found(self, *, marked: bool) -> bool:
        """Is it a plume? *marked*: the mask rule has a mark at the source too."""
        return self.score >= (SOURCE_SCORE_MIN_MARKED if marked else SOURCE_SCORE_MIN)


def _window(shape: tuple[int, ...], source_rc: tuple[int, int]) -> tuple[slice, slice]:
    """5 km around the source, moved inward at the chip's edge, or the whole of a smaller chip."""
    size = 2 * _WINDOW_HALF_PX
    row, col = (
        max(0, min(at - _WINDOW_HALF_PX, n - size)) for at, n in zip(source_rc, shape, strict=True)
    )
    return slice(row, row + size), slice(col, col + size)


def _flare_halo(chip: RetrievalChip) -> NDArray[np.bool_]:
    """Lit flares and the glow around them."""
    hot = nhi_hot_mask(chip.bands, chip.scene.spacecraft, dilate=False)
    halo = np.zeros(hot.shape, dtype=bool)
    labels, n = ndimage.label(hot, structure=_CONNECTIVITY_8)
    if n == 0:
        return halo
    excess = np.clip(chip.bands["B12"] - chip.bands["B11"] / _HALO_B11_SHARE, 0.0, None)
    ids = range(1, n + 1)
    strength = ndimage.sum(np.nan_to_num(excess), labels, ids)
    smallest, growth, largest = _HALO_PX
    reach = int(largest) + 1
    for (row, col), glow in zip(ndimage.center_of_mass(hot, labels, ids), strength, strict=True):
        radius = min(smallest + growth * float(np.sqrt(glow)), largest)
        # Bright ground can count as thousands of flares, so each is drawn in its own corner.
        top, left = max(0, int(row) - reach), max(0, int(col) - reach)
        corner = halo[top : int(row) + reach + 1, left : int(col) + reach + 1]
        rows, cols = np.ogrid[: corner.shape[0], : corner.shape[1]]
        corner |= (rows + top - row) ** 2 + (cols + left - col) ** 2 <= radius**2
    return halo


def _log_bands(chip: RetrievalChip) -> NDArray[np.float64]:
    stack = np.stack([np.asarray(chip.bands[b], dtype=np.float64) for b in _BANDS])
    return np.asarray(np.log(np.where(stack > _MIN_REFLECTANCE, stack, np.nan)))


def _misfit(
    observed: NDArray[np.float64],
    predictors: NDArray[np.float64],
    window: tuple[slice, slice],
) -> NDArray[np.float64]:
    """*observed* minus its robust linear prediction. Fitted in *window*, applied everywhere."""
    usable = np.isfinite(observed) & np.isfinite(predictors).all(axis=0)
    inside = np.zeros(observed.shape, dtype=bool)
    inside[window] = usable[window]
    out = np.full(observed.shape, np.nan)
    if int(inside.sum()) < _MIN_FIT_PX:
        return out
    x, y = predictors[:, inside].T, observed[inside]
    mean, spread = x.mean(axis=0), x.std(axis=0) + 1e-9
    x = np.c_[(x - mean) / spread, np.ones(len(x))]
    penalty = np.diag([_RIDGE] * (x.shape[1] - 1) + [0.0])
    keep = np.ones(len(y), dtype=bool)
    weights, centre = np.zeros(x.shape[1]), 0.0
    for _ in range(_FIT_ROUNDS):
        a = x[keep]
        weights = np.linalg.solve(a.T @ a + len(a) * penalty, a.T @ y[keep])
        error = y - x @ weights
        centre = float(np.median(error[keep]))
        sigma = 1.4826 * float(np.median(np.abs(error[keep] - centre)))
        keep = np.abs(error - centre) < _FIT_CUT_SIGMA * sigma
        if int(keep.sum()) < _MIN_FIT_PX:
            break
    everywhere = np.c_[(predictors[:, usable].T - mean) / spread, np.ones(int(usable.sum()))]
    out[usable] = observed[usable] - everywhere @ weights - centre
    return out


def clean_signal(
    target: RetrievalChip, days: Sequence[RetrievalChip], source_rc: tuple[int, int]
) -> NDArray[np.float64]:
    """``−ln(B12 / predicted B12)`` of the target: positive where B12 is darker than expected.

    The prediction comes from the target's own B11, B8A and visible bands, the B12/B11 ratio
    of each reference *day*, and the median reference day. It is fitted around the source,
    for each run anew. Pixels of a lit flare on the target day are NaN; on a reference day a
    flare and its glow are left out of that day alone.
    """
    window = _window(target.bands["B12"].shape, source_rc)
    now = _log_bands(target)
    past = np.stack([_log_bands(day) for day in days])
    for bands, day in zip(past, days, strict=True):
        bands[:, _flare_halo(day)] = np.nan
    with warnings.catch_warnings():
        # A pixel without data on any day stays NaN.
        warnings.simplefilter("ignore", RuntimeWarning)
        ratio = past[:, _B12] - past[:, _B11]
        ratio -= np.nanmedian(ratio[:, *window], axis=(1, 2), keepdims=True)
        usual_ratio = np.nanmedian(ratio, axis=0)
        usual = np.nanmedian(past, axis=0)
    # A day without data here borrows from the others.
    ratio = np.where(np.isfinite(ratio), ratio, usual_ratio)
    blind = [i for i in range(len(_BANDS)) if i != _B12]  # bands that show (almost) no methane
    predictors = np.concatenate([now[blind], usual[blind], ratio])
    signal = -_misfit(now[_B12], predictors, window)
    signal[nhi_hot_mask(target.bands, target.scene.spacecraft)] = np.nan
    return signal


def _over_local_noise(signal: NDArray[np.float64]) -> NDArray[np.float64]:
    sigma = robust_sigma(signal)
    seen = np.isfinite(signal)
    size = np.where(seen, np.minimum(np.abs(signal), _NOISE_CLIP_SIGMA * sigma), 0.0)
    share = ndimage.uniform_filter(seen.astype(float), _NOISE_WINDOW_PX)
    mean = ndimage.uniform_filter(size, _NOISE_WINDOW_PX) / np.maximum(share, 1e-6)
    return np.asarray(signal / np.maximum(mean * _SIGMA_PER_MEAN_ABS, _NOISE_FLOOR * sigma))


@dataclass(frozen=True)
class _Template:
    direction: float
    length_px: int
    width: tuple[float, float]


@lru_cache(maxsize=1)  # about 140 MB; every area of 5 km or more has the same shape
def _templates(
    shape: tuple[int, int],
) -> tuple[tuple[int, int], list[tuple[_Template, int, NDArray[np.complex128]]]]:
    """Padded size, and ``(template, half size, conjugate spectrum)`` of each."""
    largest = _kernel_half(max(_LENGTHS_PX))
    padded = (
        int(fft.next_fast_len(shape[0] + 2 * largest, True)),
        int(fft.next_fast_len(shape[1] + 2 * largest, True)),
    )
    out = []
    for length in _LENGTHS_PX:
        half = _kernel_half(length)
        y, x = np.mgrid[-half : half + 1, -half : half + 1].astype(float)
        for width in _WIDTHS:
            for i in range(_DIRECTIONS):
                theta = 2.0 * np.pi * i / _DIRECTIONS
                along = x * np.cos(theta) + y * np.sin(theta)
                across = np.abs(-x * np.sin(theta) + y * np.cos(theta))
                downwind = np.clip(along, 0.0, None)
                sigma = width[0] + width[1] * downwind
                upwind = np.where(along < 0, np.exp(-0.5 * (along / 1.5) ** 2), 1.0)
                core = np.exp(-0.5 * (across / sigma) ** 2) * upwind * np.exp(-downwind / length)
                core[along > _REACH * length] = 0.0
                beside = (across > 2.5 * sigma) & (across < np.maximum(4 * sigma, 2.5 * sigma + 2))
                beside &= (along > -3) & (along < _REACH * length)
                kernel = core / core.sum() - beside / beside.sum()
                kernel /= np.sqrt((kernel**2).sum())
                spectrum = np.conj(fft.rfft2(kernel, padded))
                out.append((_Template(theta, length, width), half, spectrum))
    return padded, out


def _kernel_half(length_px: int) -> int:
    return int(length_px * _REACH) + 8


def _angle_between(a: NDArray[np.float64], b: float) -> NDArray[np.float64]:
    return np.asarray(np.abs((a - b + np.pi) % (2.0 * np.pi) - np.pi))


def find_source_plume(
    signal: NDArray[np.float64], source_rc: tuple[int, int], u_ms: float, v_ms: float
) -> SourcePlume | None:
    """Test *signal* (north up, 20 m) at the source against plumes of 96 shapes and directions.

    *u_ms*/*v_ms* is the 10 m wind (toward east/north). The score is in spreads of the same
    template's answers over the window. ``None`` where nothing can be judged: too little data
    around the source, a very small chip, or a signal without spread.
    """
    window = _window(signal.shape, source_rc)
    local = signal[window]
    row, col = source_rc[0] - window[0].start, source_rc[1] - window[1].start
    near = np.isfinite(local)[
        max(0, row - _NEAR_PX) : row + _NEAR_PX + 1, max(0, col - _NEAR_PX) : col + _NEAR_PX + 1
    ]
    if near.mean() < _MIN_SEEN or min(local.shape) < 6 * _EDGE_PX or not robust_sigma(local) > 0:
        return None
    snr = _over_local_noise(local)
    sigma = robust_sigma(snr)
    if not sigma > 0.0:
        return None
    seen = np.isfinite(snr)
    clipped = np.where(seen, np.clip((snr - np.nanmedian(snr)) / sigma, *_CLIP), 0.0)
    inner = (slice(_EDGE_PX, -_EDGE_PX), slice(_EDGE_PX, -_EDGE_PX))
    top, left = max(0, row - _SOURCE_WINDOW_PX), max(0, col - _SOURCE_WINDOW_PX)
    at_source = (slice(top, row + _SOURCE_WINDOW_PX + 1), slice(left, col + _SOURCE_WINDOW_PX + 1))
    downwind = np.arctan2(-v_ms, u_ms)  # rows grow southward

    padded, templates = _templates((local.shape[0], local.shape[1]))
    spectrum = fft.rfft2(clipped, padded)
    answers, starts = [], []
    for _, half, kernel in templates:
        answer = np.roll(fft.irfft2(spectrum * kernel, padded), (half, half), (0, 1))
        answer = answer[: local.shape[0], : local.shape[1]]
        scene = answer[inner][seen[inner]]
        centre = float(np.median(scene))
        spread = 1.4826 * float(np.median(np.abs(scene - centre)))
        if not spread > 0.0:
            return None
        here = (answer[at_source] - centre) / spread
        r, c = np.unravel_index(int(here.argmax()), here.shape)
        answers.append(float(here.max()))
        starts.append((top + int(r), left + int(c)))

    answer_of = np.array(answers)
    directions = np.array([template.direction for template, _, _ in templates])
    turn = _angle_between(directions, downwind)
    weight = min(1.0, float(np.hypot(u_ms, v_ms)) / _CALM_MS)
    value = np.where(
        turn * weight <= _DOWNWIND_MAX,
        answer_of - _TURN_COST * (turn * weight / _TURN_UNIT) ** 2,
        -np.inf,
    )
    best = int(value.argmax())
    shape = templates[best][0]
    # In calm air the other directions are those away from the best answer, not from the wind.
    away = turn if weight == 1.0 else _angle_between(directions, shape.direction)
    aside = max(0.0, float(answer_of[away >= _ASIDE_MIN].max()))
    return SourcePlume(
        score=float(value[best] - _ASIDE_SHARE * aside),
        direction=shape.direction,
        length_px=shape.length_px,
        width=shape.width,
        start=starts[best],
        window=window,
        source=(row, col),
        snr=snr,
    )


def _smooth(field: NDArray[np.float64], sigma_px: float) -> NDArray[np.float64]:
    """Gaussian mean over the pixels that have data."""
    seen = np.isfinite(field)
    total = ndimage.gaussian_filter(np.where(seen, field, 0.0), sigma_px)
    weight = ndimage.gaussian_filter(seen.astype(float), sigma_px)
    return np.where(seen, total / np.maximum(weight, 1e-3), np.nan)


def _reach(plume: SourcePlume, length_px: float, width: tuple[float, float]) -> NDArray[np.bool_]:
    """Where a plume from the template's start, in its direction, can be."""
    rows, cols = np.mgrid[: plume.snr.shape[0], : plume.snr.shape[1]]
    dy, dx = rows - plume.start[0], cols - plume.start[1]
    along = dx * np.cos(plume.direction) + dy * np.sin(plume.direction)
    across = np.abs(-dx * np.sin(plume.direction) + dy * np.cos(plume.direction))
    half_width = _OUTLINE_WIDTH * (width[0] + width[1] * np.clip(along, 0.0, None)) + 1
    return np.asarray((along >= -3) & (along <= length_px) & (across <= half_width))


def _pieces(above: NDArray[np.bool_], min_area_px: int) -> tuple[NDArray[np.intp], list[int]]:
    """Connected pieces, and the labels of those that are large enough."""
    labels, n = ndimage.label(above, structure=_CONNECTIVITY_8)
    sizes = np.bincount(labels.ravel(), minlength=n + 1)
    return labels, [i for i in range(1, n + 1) if sizes[i] >= min_area_px]


def outline_source_plume(
    plume: SourcePlume,
    grid: GridSpec,
    *,
    k_sigma: float = 2.0,
    min_area_px: int = 5,
) -> PlumeMask:
    """Pixels ``k·σ`` above the scene, in the smoothed signal, where the best template puts a plume.

    What reaches the source window is kept. If nothing does, every piece inside the
    template's reach is, and the mask counts as linked: the template ties it to the source.
    """
    smooth = _smooth(plume.snr, _OUTLINE_SMOOTH_PX)
    sigma = robust_sigma(smooth)
    with np.errstate(invalid="ignore"):
        above = smooth >= np.nanmedian(smooth) + k_sigma * sigma
    row, col = plume.source
    half = _SOURCE_WINDOW_PX
    at_source = (
        slice(max(0, row - half), row + half + 1),
        slice(max(0, col - half), col + half + 1),
    )
    labels, pieces = _pieces(above & _reach(plume, _FOLLOW_REACH_PX, _FOLLOW_WIDTH), min_area_px)
    touching = [i for i in pieces if (labels[at_source] == i).any()]
    if not touching:
        reach = _reach(plume, _OUTLINE_REACH * plume.length_px, plume.width)
        labels, pieces = _pieces(above & reach, min_area_px)
    mask = np.zeros((grid.height, grid.width), dtype=bool)
    mask[plume.window] = np.isin(labels, touching or pieces)
    n_pixels = int(mask.sum())
    return PlumeMask(
        mask=mask,
        sigma=sigma,
        k_sigma=k_sigma,
        n_pixels=n_pixels,
        area_m2=n_pixels * pixel_area_m2(grid),
        source_hit=True if n_pixels else None,
        source_linked=bool(n_pixels) and not touching,
    )
