"""Shared regression metrics for the methane calibration/benchmark instruments.

These are the aggregate diagnostics that make the calibration harness
(``scripts/calibration_harness.py``) and the S2CH4 truth benchmark
(``scripts/s2ch4_benchmark.py``) falsifiable: a slope / ratio / scatter /
rank-correlation of our retrieved emission against a reference (published rates,
or the dataset's simulated truth). Pure NumPy/scipy, mypy strict — no Earth
Engine, no I/O. They are engineering diagnostics, never gated on an external
anchor.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
from numpy.typing import NDArray
from scipy.stats import spearmanr


def slope_through_origin(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64]) -> float:
    """Least-squares slope of a line through the origin: Σ(qₒ·qᵣ) / Σ(qᵣ²)."""
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    denom = float(np.sum(q_ref**2))
    if denom == 0.0:
        return float("nan")
    return float(np.sum(q_ours * q_ref) / denom)


def median_ratio(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64]) -> float:
    """median(qₒ / qᵣ) — a robust central bias, insensitive to a few outliers."""
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    return float(np.median(q_ours / q_ref))


def log_scatter(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64]) -> float:
    """Robust log-scatter s = 1.4826 · MAD(log10(qₒ / qᵣ)) — a spread, not a bias."""
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    log_ratio = np.log10(q_ours / q_ref)
    mad = float(np.median(np.abs(log_ratio - np.median(log_ratio))))
    return 1.4826 * mad


def theil_sen_slope(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64]) -> float:
    """Theil–Sen pairwise-slope estimator — a robustness cross-check on the LSQ slope.

    Median over all pairs i<j of (qₒⱼ − qₒᵢ)/(qᵣⱼ − qᵣᵢ). Reported, never gated on.
    """
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    slopes: list[float] = []
    n = len(q_ref)
    for i in range(n):
        for j in range(i + 1, n):
            dx = q_ref[j] - q_ref[i]
            if dx != 0.0:
                slopes.append(float((q_ours[j] - q_ours[i]) / dx))
    if not slopes:
        return float("nan")
    return float(np.median(slopes))


def spearman(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64]) -> tuple[float, float]:
    """Spearman rank correlation ρ and its p-value — the per-event *skill* metric.

    Reported, never gated on; ``(nan, nan)`` for n < 3 (ρ undefined).
    """
    if len(q_ours) < 3:
        return float("nan"), float("nan")
    result = spearmanr(q_ours, q_ref)
    return float(result.statistic), float(result.pvalue)


def cluster_bootstrap_ci(
    statistic: Callable[[NDArray[np.float64], NDArray[np.float64]], float],
    q_ours: NDArray[np.float64],
    q_ref: NDArray[np.float64],
    clusters: Sequence[str],
    *,
    n_draws: int = 10_000,
    seed: int = 0,
) -> tuple[float, float]:
    """95 % interval of ``statistic(q_ours, q_ref)``, resampling whole *clusters*.

    Events at one source share ground, reference days and often the same leak, so drawing
    single events would count one place several times and make the interval too narrow.
    ``(nan, nan)`` for fewer than two clusters.
    """
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    if not len(q_ours) == len(q_ref) == len(clusters):
        raise ValueError("q_ours, q_ref and clusters must have the same length.")
    members: dict[str, list[int]] = {}
    for i, name in enumerate(clusters):
        members.setdefault(name, []).append(i)
    groups = [np.asarray(m) for m in members.values()]
    if len(groups) < 2:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    draws = np.empty(n_draws)
    for d in range(n_draws):
        pick = np.concatenate([groups[g] for g in rng.integers(0, len(groups), len(groups))])
        draws[d] = statistic(q_ours[pick], q_ref[pick])
    low, high = np.quantile(draws, [0.025, 0.975])
    return float(low), float(high)


def share_within_sigma(
    q_ours: NDArray[np.float64], q_ref: NDArray[np.float64], sigma: NDArray[np.float64]
) -> float:
    """Share of pairs that differ by at most *sigma*: 0.68 if sigma is an honest 1σ."""
    diff = np.abs(np.asarray(q_ours, dtype=np.float64) - np.asarray(q_ref, dtype=np.float64))
    return float(np.mean(diff <= np.asarray(sigma, dtype=np.float64)))


def factor_holding(q_ours: NDArray[np.float64], q_ref: NDArray[np.float64], share: float) -> float:
    """Smallest factor f with *share* of the references within ``[qₒ/f, qₒ·f]``.

    Taken around our rate as it is reported, not around the median ratio, so a bias makes
    it larger: it answers how far off a single rate may be.
    """
    q_ours = np.asarray(q_ours, dtype=np.float64)
    q_ref = np.asarray(q_ref, dtype=np.float64)
    return float(np.exp(np.quantile(np.abs(np.log(q_ours / q_ref)), share)))
