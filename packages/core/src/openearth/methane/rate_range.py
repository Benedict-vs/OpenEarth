"""Range in which another reading of the same plume is expected, for a rate at a known source.

The Monte Carlo of ``ime.py`` carries the wind, the formula and the noise. Most of the error
lies elsewhere, in the outline and in ground that darkened along with the gas, and it grows with
the rate. So the range is not derived but measured: on plumes that UNEP-IMEO published from the
same Sentinel-2 images, it is the spread of ``ln(UNEP's rate / ours)`` as a function of two
numbers every result has, our rate and how dark the mark is.

It says where UNEP's rate lies, which is an estimate from the same image too. It is no interval
around the true emission (methods §8.13).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openearth.methane.constants import M_CH4_KG_PER_MOL

if TYPE_CHECKING:
    from openearth.methane.ime import EmissionEstimate

# Quantiles of ln(UNEP's rate / ours): constant, per ln(rate in t/h), the same again from
# 10 t/h on, and per ln(darkness) - 1 for large rates. Weighted quantile regression on
# 767 plumes that had served earlier tests (methods §8.13).
_COEFFICIENTS: dict[str, tuple[float, float, float, float]] = {
    "p05": (-0.576, -0.458, 0.518, -1.048),
    "p16": (-0.361, -0.279, 0.288, -1.118),
    "p84": (0.768, -0.300, 0.229, -0.033),
    "p95": (1.407, -0.471, 0.378, -0.021),
}
_BEND_T_H = 10.0
# The darkness of a mark counts from the first rate on, and in full from the second.
_LARGE_T_H = (5.0, 20.0)
# Ends of what the plumes cover. Beyond them the factor stays what it is at the end.
_RATE_T_H = (0.7, 60.0)
_DARKNESS = (1.5, 15.0)


@dataclass(frozen=True)
class RateRange:
    """Quantiles of UNEP's rate given ours (kg/h): two in three plumes lie between ``p16`` and
    ``p84``, nine in ten between ``p05`` and ``p95``."""

    p05_kg_h: float
    p16_kg_h: float
    p84_kg_h: float
    p95_kg_h: float


def mark_darkness(emission: EmissionEstimate) -> float:
    """Mean ΔΩ under the mask over the noise of a pixel outside it."""
    area_m2 = emission.l_m**2
    return emission.ime_kg / (area_m2 * M_CH4_KG_PER_MOL) / emission.sigma_noise_delta_omega


def source_rate_range(emission: EmissionEstimate) -> RateRange | None:
    """The range for a rate measured on the outline of the source test, which it was fitted on.

    None where the estimate lacks a number it needs.
    """
    if not (emission.q_kg_h > 0 and emission.l_m > 0 and emission.sigma_noise_delta_omega > 0):
        return None
    darkness = mark_darkness(emission)
    if not darkness > 0:
        return None
    log_rate = math.log(_clip(emission.q_kg_h / 1000, _RATE_T_H))
    low, high = (math.log(rate) for rate in _LARGE_T_H)
    large = _clip((log_rate - low) / (high - low), (0.0, 1.0))
    terms = (
        1.0,
        log_rate,
        max(log_rate - math.log(_BEND_T_H), 0.0),
        large * (math.log(_clip(darkness, _DARKNESS)) - 1),
    )
    # Each quantile has its own fit, and nothing but the sorting keeps them from crossing.
    logs = sorted(
        sum(c * t for c, t in zip(row, terms, strict=True)) for row in _COEFFICIENTS.values()
    )
    return RateRange(*(emission.q_kg_h * math.exp(v) for v in logs))


def _clip(value: float, ends: tuple[float, float]) -> float:
    return min(max(value, ends[0]), ends[1])
