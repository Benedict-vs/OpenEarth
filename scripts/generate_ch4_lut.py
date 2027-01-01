#!/usr/bin/env python
"""Generate the committed CH4 absorption LUTs (``ch4_lut_v6.npz`` and ``ch4_lut_mask.npz``).

Run manually, once, with network access (HITRAN line tables are cached in the
scratch directory and re-used offline on later runs):

    uv run --group lut python scripts/generate_ch4_lut.py            # reporting LUT
    uv run --group lut python scripts/generate_ch4_lut.py --mask-lut # frozen mask LUT

The runtime library never imports this script or HAPI — it loads only the
committed ``.npz`` via :mod:`openearth.methane.conversion`. HITRAN line tables
are fetched into a scratch directory and are **not** committed; the Sentinel-2
SRF extract (``scripts/data/s2_srf_b11_b12.csv``) and the resulting ``.npz``
are.

Physics (layered Beer–Lambert band transmittance, no scattering):

  The background column Ω0 is distributed over the US Standard Atmosphere 1976
  as ``N_LAYERS`` equal-mass layers (well-mixed CH4 ⇒ absorber fraction =
  pressure fraction), each with its own absorber-weighted (T_i, p_i) and its
  own HITRAN Voigt cross section σ_i(ν). The plume enhancement ΔΩ sits in the
  lowest ``ENHANCEMENT_TOP_M`` of the atmosphere at that slab's own
  absorber-weighted conditions — the vertical placement Varon et al. 2021
  (AMT 14:2771) assume in their 100-layer reference model. This replaces the
  v1/v2 single-effective-layer collapse, where one (T, p) was applied to both
  background *and* enhancement: narrow 0.5-atm plume lines coincide exactly
  with the background-saturated cores and understate the marginal absorption,
  while surface-pressure background lines overstate the band absorption.

    τ_bg(ν)        = Σ_i [Ω_CH4,i k_CH4,i(ν) + Ω_H2O,i k_H2O,i(ν) + Ω_CO2,i k_CO2,i(ν)]
    w(ν; AMF)      = SRF_b(ν) · E_ν(ν) · e^{−AMF·τ_bg}
    m_b(ΔΩ, AMF)   = ∫ w e^{−AMF·ΔΩ·k_enh} dν / ∫ w dν − 1
    m_MBSP(ΔΩ)     = (1 + m_B12) / (1 + m_B11) − 1

v4 adds interfering **H2O** (AFGL US Standard profile — USSA 1976 is dry) and
**CO2** (well-mixed, 420 ppm) to the background optical depth τ_bg, and weights
the band by the **TSIS-1 HSRS** solar irradiance E_ν (λ² Jacobian applied). The
enhancement slab stays CH4-only. Computed separately for Sentinel-2A, -2B and
-2C (their B12 SRFs differ enough to matter). HAPI is imported lazily so
the pure profile + band helpers below can be unit-tested without it.

v6 adds Sentinel-2C and changes nothing else. The physics of the mask LUT is frozen
at v3 (no interfering gases, no solar weighting), so that masks do not move when the
reporting LUT does; ``--mask-lut`` repeats that physics. Both runs refuse to write
unless they reproduce the committed 2A and 2B curves, which are kept as they are.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

# Kept in lockstep with openearth.methane.constants (which the script must not
# depend on structurally — it may run in an environment without the package).
AVOGADRO_PER_MOL = 6.02214076e23
OMEGA_CH4_BACKGROUND_MOL_M2 = 0.65
# Vertical column of dry air P0/(g·M_air) — for the well-mixed CO2 background column.
OMEGA_AIR_MOL_M2 = 3.567e5

# HITRAN molecule 6 = CH4; global isotopologue ids for the main isotopologues
# (12CH4, 13CH4, CH3D, and 13CH3D). See hitran.org isotopologue metadata.
CH4_ISO_GLOBAL_IDS = [32, 33, 34, 35]
# Interfering absorbers (v4). HITRAN molecule 1 = H2O, 2 = CO2; main isotopologue
# global ids (H2O: 161/181/171/HDO; CO2: 626/636/628) — same policy as CH4.
H2O_ISO_GLOBAL_IDS = [1, 2, 3, 4]
CO2_ISO_GLOBAL_IDS = [7, 8, 9]
# CO2 is well-mixed; 420 ppm is a declared modeling constant (NOAA GML global mean is
# ~423 ppm in 2024 — the LUT is insensitive at this precision). H2O is NOT well-mixed and
# comes from the AFGL US Standard profile (USSA 1976 is a dry atmosphere).
CO2_VMR_PPM = 420.0

# SRF-supported band ranges in wavenumber (cm⁻¹) with a ±50 cm⁻¹ margin so the
# Voigt wings are captured. B11 ≈ 5946–6497, B12 ≈ 4310–4812.
BAND_NU_RANGES = {"B11": (5896.0, 6547.0), "B12": (4260.0, 4862.0)}

WAVENUMBER_STEP = 0.005  # cm⁻¹

# ── Vertical discretisation ──
# The well-mixed background is split into equal-mass layers of the US Standard
# Atmosphere 1976 (each layer's absorber-weighted T/p feeds its own Voigt cross
# section); the enhancement is a near-surface slab per Varon et al. 2021 ("the
# methane enhancement is presumed to be in the lowest 500 m of the atmosphere").
N_LAYERS = 16
ENHANCEMENT_TOP_M = 500.0

# US Standard Atmosphere 1976: (base altitude m, base temperature K, lapse K/m)
# up to 47 km. The ~0.1 % of column mass above 47 km is folded into the top
# layer's weight by normalising the layer fractions to 1.
_USSA_BASES = (
    (0.0, 288.15, -6.5e-3),
    (11_000.0, 216.65, 0.0),
    (20_000.0, 216.65, 1.0e-3),
    (32_000.0, 228.65, 2.8e-3),
)
_USSA_TOP_M = 47_000.0
P0_PA = 101_325.0
_G0 = 9.80665  # m/s²
_R_AIR = 287.053  # J/(kg·K)
_M_AIR_KG = 0.0289644  # dry-air molar mass, kg/mol

REPO_ROOT = Path(__file__).resolve().parent.parent
SRF_DOCUMENT = (
    "ESA Sentinel-2 Spectral Response Functions, "
    "COPE-GSEG-EOPG-TN-15-0007 issue 4.0 (2024), via scripts/data/s2_srf_b11_b12.csv"
)
SRF_CSV = REPO_ROOT / "scripts" / "data" / "s2_srf_b11_b12.csv"
SOLAR_CSV = REPO_ROOT / "scripts" / "data" / "tsis1_hsrs_b11_b12.csv"
AFGL_H2O_CSV = REPO_ROOT / "scripts" / "data" / "afgl_us_standard_h2o.csv"
DATA_DIR = REPO_ROOT / "packages" / "core" / "src" / "openearth" / "methane" / "data"
LUT_OUT = DATA_DIR / "ch4_lut_v6.npz"
# What a run must reproduce before it writes: a drift in HITRAN or HAPI would otherwise
# give 2C a curve that does not belong to the 2A and 2B ones next to it.
LUT_BEFORE_S2C = DATA_DIR / "ch4_lut_v5.npz"
MASK_LUT = DATA_DIR / "ch4_lut_mask.npz"
SPACECRAFT_KEYS = ("s2a", "s2b", "s2c")

# The ΔΩ × AMF grid the runtime interpolates over. The ΔΩ top end is 6.0 (v4: 3.0,
# v2: 2.0) so saturated super-emitter cores (Tier 1 F3: gulf-of-thailand 67 %,
# turkmenistan-south 34 % in-mask hi-clip) invert to finite columns instead of
# capping. The step stays exactly 0.01, so the first 351 points coincide bit-for-bit
# with v4 (the shared-subgrid identity test). The lo end stays −0.5 (Ω_bg = 0.65;
# a lower edge would tabulate negative total columns).
DELTA_OMEGA_GRID = np.linspace(-0.5, 6.0, 651)  # mol/m²
AMF_GRID = np.round(np.arange(2.0, 4.0 + 1e-9, 0.25), 4)  # 9 points, 2.0…4.0


# ── US Standard Atmosphere 1976 (pure; unit-tested offline) ──


def us_standard_profile(
    z_m: NDArray[np.float64],
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Temperature (K) and pressure (Pa) of the US Std Atmosphere 1976 at *z_m*.

    Analytic piecewise-lapse hydrostatic profile, valid for 0 ≤ z ≤ 47 km.
    """
    t = np.empty_like(z_m)
    p = np.empty_like(z_m)
    p_base = P0_PA
    for i, (z_base, t_base, lapse) in enumerate(_USSA_BASES):
        z_top = _USSA_BASES[i + 1][0] if i + 1 < len(_USSA_BASES) else _USSA_TOP_M
        mask = (z_m >= z_base) & (z_m <= z_top)
        dz = z_m[mask] - z_base
        if lapse == 0.0:
            t[mask] = t_base
            p[mask] = p_base * np.exp(-_G0 * dz / (_R_AIR * t_base))
        else:
            t[mask] = t_base + lapse * dz
            p[mask] = p_base * (t[mask] / t_base) ** (-_G0 / (_R_AIR * lapse))
        # Advance the hydrostatic base to the top of this lapse segment.
        dz_full = z_top - z_base
        t_top = t_base + lapse * dz_full
        if lapse == 0.0:
            p_base *= float(np.exp(-_G0 * dz_full / (_R_AIR * t_base)))
        else:
            p_base *= float((t_top / t_base) ** (-_G0 / (_R_AIR * lapse)))
    return t, p


def _fine_profile() -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Fine-grained (z, T, p) sampling used for the absorber-weighted means."""
    z = np.linspace(0.0, _USSA_TOP_M, 47_001)
    t, p = us_standard_profile(z)
    return z, t, p


def equal_mass_layers(n_layers: int) -> list[tuple[float, float, float]]:
    """Split the column into *n_layers* equal-mass slabs.

    Returns ``[(mass_fraction, p_eff_atm, t_eff_k), …]`` from the surface up,
    with per-slab absorber-weighted (Curtis–Godson) mean pressure/temperature.
    For a well-mixed absorber the mass fraction is the absorber fraction; the
    fractions are normalised to sum to 1 so Ω0 is preserved exactly despite
    the 47 km truncation.
    """
    _, t, p = _fine_profile()
    dp = -np.diff(p)
    p_mid = 0.5 * (p[1:] + p[:-1])
    t_mid = 0.5 * (t[1:] + t[:-1])
    edges = np.linspace(P0_PA, float(p[-1]), n_layers + 1)  # decreasing pressure edges
    out: list[tuple[float, float, float]] = []
    total = float(dp.sum())
    for i in range(n_layers):
        mask = (p_mid <= edges[i]) & (p_mid > edges[i + 1])
        w = dp[mask]
        frac = float(w.sum()) / total
        p_eff = float((p_mid[mask] * w).sum() / w.sum()) / P0_PA  # atm (P0 ≡ 1 atm here)
        t_eff = float((t_mid[mask] * w).sum() / w.sum())
        out.append((frac, p_eff, t_eff))
    return out


def slab_conditions(z_top_m: float) -> tuple[float, float]:
    """Absorber-weighted (p_atm, T_K) of the slab from the surface to *z_top_m*."""
    z, t, p = _fine_profile()
    dp = -np.diff(p)
    p_mid = 0.5 * (p[1:] + p[:-1])
    t_mid = 0.5 * (t[1:] + t[:-1])
    mask = 0.5 * (z[1:] + z[:-1]) < z_top_m
    w = dp[mask]
    return float((p_mid[mask] * w).sum() / w.sum()) / P0_PA, float(
        (t_mid[mask] * w).sum() / w.sum()
    )


# ── Pure band physics (unit-tested with a synthetic top-hat SRF + constant k) ──


def band_fractional_signals(
    nu: NDArray[np.float64],
    srf: NDArray[np.float64],
    tau_bg_vert: NDArray[np.float64],
    k_enh: NDArray[np.float64],
    delta_omegas: NDArray[np.float64],
    amf: float,
) -> NDArray[np.float64]:
    """Per-band fractional signals m_b(ΔΩ) = T_b(Ω0+ΔΩ)/T_b(Ω0) − 1.

    ``tau_bg_vert`` is the *vertical* background optical depth Ω0·Σ f_i k_i(ν);
    ``k_enh`` the enhancement-slab absorption per unit column (m²/mol,
    = N_A·1e-4·σ_enh). The background weighting means the enhancement only
    produces signal where the background hasn't already saturated the band.
    """
    w = srf * np.exp(-amf * tau_bg_vert)
    den = float(np.trapezoid(w, nu))
    out = np.empty_like(delta_omegas)
    for j, d_omega in enumerate(delta_omegas):
        num = float(np.trapezoid(w * np.exp(-amf * d_omega * k_enh), nu))
        out[j] = num / den - 1.0
    return out


def band_fractional_signal(
    nu: NDArray[np.float64],
    srf: NDArray[np.float64],
    tau_bg_vert: NDArray[np.float64],
    k_enh: NDArray[np.float64],
    delta_omega: float,
    amf: float,
) -> float:
    """Scalar wrapper over :func:`band_fractional_signals`.

    With a top-hat SRF and constant k this reduces analytically to
    ``exp(−AMF·ΔΩ·k) − 1`` for any background τ (the anchor for the unit test).
    """
    return float(
        band_fractional_signals(nu, srf, tau_bg_vert, k_enh, np.array([delta_omega]), amf)[0]
    )


# ── SRF loading + resampling (pure) ──


def load_srf_csv(path: Path) -> dict[str, NDArray[np.float64]]:
    """Load the committed B11/B12 SRF extract into named float arrays."""
    columns: dict[str, list[float]] = {}
    with path.open() as f:
        reader = csv.DictReader(row for row in f if not row.startswith("#"))
        assert reader.fieldnames is not None
        for name in reader.fieldnames:
            columns[name] = []
        for row in reader:
            for name in reader.fieldnames:
                columns[name].append(float(row[name]))
    return {name: np.asarray(vals, dtype=np.float64) for name, vals in columns.items()}


def srf_on_nu_grid(
    nu_grid: NDArray[np.float64],
    wavelength_nm: NDArray[np.float64],
    srf_col: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Resample an SRF from wavelength (nm) onto an increasing wavenumber grid.

    ν [cm⁻¹] = 1e7 / λ [nm]. Response outside the tabulated support is 0.
    """
    nu_src = 1e7 / wavelength_nm
    order = np.argsort(nu_src)
    nu_sorted = nu_src[order]
    srf_sorted = srf_col[order]
    return np.asarray(
        np.interp(nu_grid, nu_sorted, srf_sorted, left=0.0, right=0.0), dtype=np.float64
    )


# ── Solar irradiance weighting (v4; pure, λ²-Jacobian unit-tested) ──


def load_solar_csv(path: Path) -> dict[str, NDArray[np.float64]]:
    """Load the committed TSIS-1 HSRS extract (wavelength_nm, irradiance_w_m2_nm)."""
    return load_srf_csv(path)


def solar_e_nu_on_grid(
    nu_grid: NDArray[np.float64],
    wavelength_nm: NDArray[np.float64],
    e_lambda: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Solar irradiance *shape* on a wavenumber grid, via the λ² Jacobian.

    The HSRS is per-wavelength (E_λ). The LUT integrates in wavenumber, so the shape must be
    converted with ``E_ν = E_λ · |dλ/dν| = E_λ · λ²/1e7`` **before** interpolating onto the ν
    grid (constant factors cancel in the band-weight normalisation, but λ² varies ~20-27 %
    across a band and must not be dropped). Returns 0 outside the tabulated support.
    """
    nu_src = 1e7 / wavelength_nm
    e_nu_src = e_lambda * wavelength_nm**2  # λ² Jacobian (shape only; 1e7 cancels)
    order = np.argsort(nu_src)
    return np.asarray(
        np.interp(nu_grid, nu_src[order], e_nu_src[order], left=0.0, right=0.0),
        dtype=np.float64,
    )


# ── AFGL H2O background profile (v4; USSA 1976 is dry) ──


def load_afgl_h2o(path: Path) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Load the AFGL US Standard H2O profile: (pressure_Pa, vmr) sorted surface-first."""
    cols = load_srf_csv(path)  # reuses the '#'-comment + named-column reader
    p_pa = cols["p_mb"] * 100.0
    vmr = cols["h2o_vmr_ppmv"] * 1e-6
    order = np.argsort(-p_pa)  # decreasing pressure = surface first
    return p_pa[order], vmr[order]


def layer_h2o_columns(
    n_layers: int, afgl_p_pa: NDArray[np.float64], afgl_vmr: NDArray[np.float64]
) -> NDArray[np.float64]:
    """H2O column (mol/m²) in each equal-mass layer: Ω = ∫ vmr dp / (g·M_air).

    Integrates the AFGL vmr(p) over each layer's pressure span (the same equal-Δp edges
    ``equal_mass_layers`` uses), so H2O — concentrated near the surface — is placed correctly
    rather than treated as well-mixed.
    """
    _, _, p = _fine_profile()
    edges = np.linspace(P0_PA, float(p[-1]), n_layers + 1)  # decreasing pressure edges
    p_inc = afgl_p_pa[::-1]  # ascending for np.interp
    vmr_inc = afgl_vmr[::-1]
    cols = np.empty(n_layers)
    for i in range(n_layers):
        p_bot, p_top = float(edges[i]), float(edges[i + 1])  # p_bot > p_top
        p_grid = np.linspace(p_top, p_bot, 400)
        vmr_grid = np.interp(p_grid, p_inc, vmr_inc)
        cols[i] = float(np.trapezoid(vmr_grid, p_grid)) / (_G0 * _M_AIR_KG)
    return cols


# ── HAPI cross sections (network on first run; lazy import) ──


def compute_layer_cross_sections(
    scratch_dir: Path,
    layers: list[tuple[float, float, float]],
    enh_conditions: tuple[float, float],
    *,
    pin_grid: bool = True,
) -> dict[str, tuple[NDArray[np.float64], list[NDArray[np.float64]], NDArray[np.float64]]]:
    """Voigt cross sections per band: one σ_i per background layer + σ_enh.

    Returns ``{band: (nu, [sigma_layer, …], sigma_enh)}`` with σ in
    cm²/molecule. Cached HITRAN tables in *scratch_dir* are re-used; fetching
    happens only when a band's table is missing (requires network). ``pin_grid=False``
    leaves the ν grid to HAPI, as in v3, whose curves the mask LUT holds.
    """
    import hapi

    scratch_dir.mkdir(parents=True, exist_ok=True)
    hapi.db_begin(str(scratch_dir))

    def sigma_at(
        table: str, t_k: float, p_atm: float, wn_range: tuple[float, float] | None
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        # Pin WavenumberRange so EVERY gas/layer lands on the identical grid
        # arange(nu_min, nu_max, step); HAPI's default auto-range differs per line list.
        nu, coef = hapi.absorptionCoefficient_Voigt(
            SourceTables=table,
            Environment={"T": t_k, "p": p_atm},
            WavenumberRange=wn_range,
            WavenumberStep=WAVENUMBER_STEP,
            HITRAN_units=True,  # σ in cm²/molecule
            Diluent={"air": 1.0},
        )
        return np.asarray(nu, dtype=np.float64), np.asarray(coef, dtype=np.float64)

    p_enh, t_enh = enh_conditions
    out: dict[str, tuple[NDArray[np.float64], list[NDArray[np.float64]], NDArray[np.float64]]] = {}
    for band, (nu_min, nu_max) in BAND_NU_RANGES.items():
        table = f"CH4_{band}"
        wn_range = (nu_min, nu_max) if pin_grid else None
        if not (scratch_dir / f"{table}.header").exists():
            try:
                hapi.fetch_by_ids(table, CH4_ISO_GLOBAL_IDS, nu_min, nu_max)
            except Exception:
                hapi.fetch(table, 6, 1, nu_min, nu_max)
        nu_ref: NDArray[np.float64] | None = None
        sigmas: list[NDArray[np.float64]] = []
        for _, p_atm, t_k in layers:
            nu, sigma = sigma_at(table, t_k, p_atm, wn_range)
            if nu_ref is None:
                nu_ref = nu
            else:
                assert nu.shape == nu_ref.shape, "HAPI ν grids must match across layers"
            sigmas.append(sigma)
        assert nu_ref is not None
        _, sigma_enh = sigma_at(table, t_enh, p_enh, wn_range)
        out[band] = (nu_ref, sigmas, sigma_enh)
    return out


def compute_interfering_cross_sections(
    scratch_dir: Path,
    layers: list[tuple[float, float, float]],
) -> dict[str, dict[str, list[NDArray[np.float64]]]]:
    """Per-layer H2O + CO2 Voigt cross sections per band (v4 interfering absorbers).

    Returns ``{band: {"h2o": [σ_i…], "co2": [σ_i…]}}`` in cm²/molecule, on the SAME ν grid
    as ``compute_layer_cross_sections`` (verified per layer). HITRAN molecules 1 = H2O,
    2 = CO2; cached tables are re-used, fetching only when a table is missing.
    """
    import hapi

    scratch_dir.mkdir(parents=True, exist_ok=True)
    hapi.db_begin(str(scratch_dir))
    gases = {"h2o": (1, H2O_ISO_GLOBAL_IDS), "co2": (2, CO2_ISO_GLOBAL_IDS)}

    out: dict[str, dict[str, list[NDArray[np.float64]]]] = {}
    for band, (nu_min, nu_max) in BAND_NU_RANGES.items():
        out[band] = {}
        for gas, (molecule, iso_ids) in gases.items():
            table = f"{gas.upper()}_{band}"
            if not (scratch_dir / f"{table}.header").exists():
                try:
                    hapi.fetch_by_ids(table, iso_ids, nu_min, nu_max)
                except Exception:
                    hapi.fetch(table, molecule, 1, nu_min, nu_max)
            sigmas: list[NDArray[np.float64]] = []
            for _, p_atm, t_k in layers:
                _, coef = hapi.absorptionCoefficient_Voigt(
                    SourceTables=table,
                    Environment={"T": t_k, "p": p_atm},
                    WavenumberRange=(nu_min, nu_max),
                    WavenumberStep=WAVENUMBER_STEP,
                    HITRAN_units=True,
                    Diluent={"air": 1.0},
                )
                sigmas.append(np.asarray(coef, dtype=np.float64))
            out[band][gas] = sigmas
    return out


# ── LUT assembly ──


def build_lut_arrays(
    cross_sections: dict[
        str, tuple[NDArray[np.float64], list[NDArray[np.float64]], NDArray[np.float64]]
    ],
    interfering: dict[str, dict[str, list[NDArray[np.float64]]]],
    layers: list[tuple[float, float, float]],
    srf: dict[str, NDArray[np.float64]],
    solar: dict[str, NDArray[np.float64]] | None,
    h2o_columns: NDArray[np.float64],
    delta_omegas: NDArray[np.float64] = DELTA_OMEGA_GRID,
) -> dict[str, NDArray[np.float64]]:
    """Assemble the (M, N) MBSP fractional-signal grids for S2A, S2B and S2C.

    v4: the background optical depth adds interfering H2O + CO2 absorption, and the band
    weight adds the TSIS-1 solar irradiance shape (E_ν). The enhancement slab stays CH4-only
    (a plume adds methane, not water) — interfering gases matter through the *background*
    transmittance that shapes the band weight.

    With ``interfering={}`` and ``solar=None`` this is the v3 physics of the mask LUT.
    """
    wl = srf["wavelength_nm"]
    fracs = np.array([f for f, _, _ in layers])
    to_k = AVOGADRO_PER_MOL * 1e-4  # σ [cm²/molec] → k [m²/mol]
    # Per-layer background columns (mol/m²): CH4 well-mixed, CO2 well-mixed at CO2_VMR_PPM,
    # H2O from the AFGL profile (already per-layer).
    ch4_columns = OMEGA_CH4_BACKGROUND_MOL_M2 * fracs
    co2_columns = (CO2_VMR_PPM * 1e-6 * OMEGA_AIR_MOL_M2) * fracs

    per_band: dict[str, tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]] = {}
    for band, (nu, sigmas, sigma_enh) in cross_sections.items():
        k_ch4 = np.stack(sigmas) * to_k  # (L, nnu)
        tau_bg_vert = np.tensordot(ch4_columns, k_ch4, axes=1)
        if interfering:
            k_h2o = np.stack(interfering[band]["h2o"]) * to_k
            k_co2 = np.stack(interfering[band]["co2"]) * to_k
            tau_bg_vert = (
                tau_bg_vert
                + np.tensordot(h2o_columns, k_h2o, axes=1)
                + np.tensordot(co2_columns, k_co2, axes=1)
            )
        per_band[band] = (nu, tau_bg_vert, sigma_enh * to_k)

    def band_weight(nu: NDArray[np.float64], column: str) -> NDArray[np.float64]:
        # Band weight base = SRF · E_ν (solar-radiance weighting; normalisation cancels).
        weight = srf_on_nu_grid(nu, wl, srf[column])
        if solar is None:
            return weight
        return weight * solar_e_nu_on_grid(nu, solar["wavelength_nm"], solar["irradiance_w_m2_nm"])

    n = delta_omegas.size
    m = AMF_GRID.size
    out: dict[str, NDArray[np.float64]] = {}
    for key in SPACECRAFT_KEYS:
        nu11, tau11, k11 = per_band["B11"]
        nu12, tau12, k12 = per_band["B12"]
        w11 = band_weight(nu11, f"{key}_b11")
        w12 = band_weight(nu12, f"{key}_b12")
        grid = np.empty((m, n), dtype=np.float64)
        for i, amf in enumerate(AMF_GRID):
            m11 = band_fractional_signals(nu11, w11, tau11, k11, delta_omegas, float(amf))
            m12 = band_fractional_signals(nu12, w12, tau12, k12, delta_omegas, float(amf))
            grid[i] = (1.0 + m12) / (1.0 + m11) - 1.0
        out[key] = grid
    return out


def _git_hash() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip()
    except Exception:
        return "unknown"


def keep_committed_curves(
    grids: dict[str, NDArray[np.float64]], committed: Path, *, rtol: float = 1e-9
) -> dict[str, NDArray[np.float64]]:
    """The 2A and 2B curves of *committed* with the new 2C curve beside them.

    Exits when the run does not reproduce the committed ones to *rtol*.
    """
    out = dict(grids)
    with np.load(committed, allow_pickle=False) as npz:
        for key in ("s2a", "s2b"):
            old = np.asarray(npz[f"m_{key}"], dtype=np.float64)
            if old.shape != grids[key].shape or not np.allclose(
                old, grids[key], rtol=rtol, atol=1e-12
            ):
                raise SystemExit(f"{key}: this run does not reproduce {committed.name}")
            print(f"{key}: max |difference| to {committed.name}: {np.abs(old - grids[key]).max()}")
            out[key] = old
    return out


def add_s2c_to_mask_lut(
    cross_sections: dict[
        str, tuple[NDArray[np.float64], list[NDArray[np.float64]], NDArray[np.float64]]
    ],
    layers: list[tuple[float, float, float]],
    srf: dict[str, NDArray[np.float64]],
) -> None:
    """Write ``ch4_lut_mask.npz`` with a 2C curve from the same (v3) physics as its others."""
    with np.load(MASK_LUT, allow_pickle=False) as npz:
        delta_omega = np.asarray(npz["delta_omega"], dtype=np.float64)
        provenance = json.loads(str(npz["provenance"]))
    grids = build_lut_arrays(
        cross_sections, {}, layers, srf, None, np.zeros(len(layers)), delta_omega
    )
    grids = keep_committed_curves(grids, MASK_LUT)
    provenance["s2c_added"] = {
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "srf_document": SRF_DOCUMENT,
        "script_git_hash": _git_hash(),
        "note": "same physics as s2a and s2b, whose curves are unchanged from mask-1",
    }
    np.savez_compressed(
        MASK_LUT,
        delta_omega=delta_omega,
        amf=AMF_GRID,
        **{f"m_{key}": grids[key] for key in SPACECRAFT_KEYS},
        version="mask-2",
        provenance=json.dumps(provenance),
    )
    print(f"Wrote {MASK_LUT}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scratch",
        type=Path,
        default=Path.home() / ".cache" / "openearth" / "hitran",
        help="Directory for HITRAN line tables (not committed).",
    )
    parser.add_argument("--out", type=Path, default=LUT_OUT)
    parser.add_argument(
        "--mask-lut",
        action="store_true",
        help="Add the 2C curve to the frozen mask LUT instead of writing the reporting LUT.",
    )
    args = parser.parse_args()

    layers = equal_mass_layers(N_LAYERS)
    enh_p_atm, enh_t_k = slab_conditions(ENHANCEMENT_TOP_M)
    srf = load_srf_csv(SRF_CSV)
    if args.mask_lut:
        cross_sections = compute_layer_cross_sections(
            args.scratch, layers, (enh_p_atm, enh_t_k), pin_grid=False
        )
        add_s2c_to_mask_lut(cross_sections, layers, srf)
        return
    solar = load_solar_csv(SOLAR_CSV)
    afgl_p_pa, afgl_vmr = load_afgl_h2o(AFGL_H2O_CSV)
    h2o_columns = layer_h2o_columns(N_LAYERS, afgl_p_pa, afgl_vmr)
    cross_sections = compute_layer_cross_sections(args.scratch, layers, (enh_p_atm, enh_t_k))
    interfering = compute_interfering_cross_sections(args.scratch, layers)
    grids = build_lut_arrays(cross_sections, interfering, layers, srf, solar, h2o_columns)
    grids = keep_committed_curves(grids, LUT_BEFORE_S2C)

    # Fix 5: the extended ΔΩ range only helps if the forward curve stays invertible.
    # Assert m(ΔΩ) is strictly monotone (decreasing) for every spacecraft × AMF and
    # report dm/dΔΩ at the top edge — the Beer–Lambert curve flattens with saturation,
    # so a slope that decays toward zero would make the top-of-range inversion
    # ill-conditioned. Recorded in the commit message regardless.
    d_omega_step = float(DELTA_OMEGA_GRID[-1] - DELTA_OMEGA_GRID[-2])
    for key, arr in grids.items():
        diffs = np.diff(arr, axis=1)  # (M, N-1)
        if not np.all(diffs < 0.0):
            raise SystemExit(f"{key}: m(ΔΩ) is not strictly decreasing — inversion is ill-posed")
        top_slopes = diffs[:, -1] / d_omega_step  # dm/dΔΩ at ΔΩ = 6.0, per AMF
        print(
            f"{key}: dm/dΔΩ at ΔΩ={DELTA_OMEGA_GRID[-1]:.1f} "
            f"∈ [{float(top_slopes.min()):.5f}, {float(top_slopes.max()):.5f}] over AMF"
        )

    provenance = {
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "hitran_fetch_date": datetime.now(UTC).date().isoformat(),
        "hitran_molecule": "CH4 (6) enhancement + background; H2O (1) + CO2 (2) background",
        "hitran_isotopologue_global_ids": {
            "ch4": CH4_ISO_GLOBAL_IDS,
            "h2o": H2O_ISO_GLOBAL_IDS,
            "co2": CO2_ISO_GLOBAL_IDS,
        },
        "srf_document": SRF_DOCUMENT,
        "solar_reference": (
            "TSIS-1 HSRS v1 (Coddington et al. 2021, doi:10.1029/2020GL091709; LASP LISIRD), "
            "via scripts/data/tsis1_hsrs_b11_b12.csv; E_λ→E_ν λ² Jacobian applied"
        ),
        "interfering_gases": {
            "co2_vmr_ppm": CO2_VMR_PPM,
            "co2_note": "well-mixed; declared modeling constant (NOAA GML ~423 ppm 2024)",
            "h2o_profile": (
                "AFGL US Standard (Anderson et al. 1986, AFGL-TR-86-0110 Table 1f); USSA 1976 is "
                "dry, so H2O comes from AFGL, via scripts/data/afgl_us_standard_h2o.csv"
            ),
            "h2o_total_column_mol_m2": round(float(np.sum(h2o_columns)), 2),
        },
        "model": (
            "layered Beer-Lambert with interfering absorbers + solar-radiance weighting (v6): "
            "well-mixed CH4/CO2 + AFGL H2O background over the US Standard Atmosphere 1976 in "
            "equal-mass layers (per-layer absorber-weighted T/p Voigt cross sections); band weight "
            "w(ν) = SRF(ν)·E_ν(ν)·e^(−AMF·τ_bg); enhancement CH4-only in the lowest "
            f"{ENHANCEMENT_TOP_M:.0f} m (Varon et al. 2021 placement). v4 physics unchanged; v5 "
            "extends the ΔΩ grid to 6.0 mol/m² (first 351 points identical to v4); v6 adds "
            "Sentinel-2C (2A and 2B identical to v5)."
        ),
        "n_layers": N_LAYERS,
        "layer_mass_fractions": [round(f, 6) for f, _, _ in layers],
        "layer_pressure_atm": [round(p, 4) for _, p, _ in layers],
        "layer_temperature_k": [round(t, 2) for _, _, t in layers],
        "layer_h2o_columns_mol_m2": [round(float(c), 5) for c in h2o_columns],
        "enhancement_layer": {
            "top_m": ENHANCEMENT_TOP_M,
            "pressure_atm": round(enh_p_atm, 4),
            "temperature_k": round(enh_t_k, 2),
        },
        "wavenumber_step_cm_inv": WAVENUMBER_STEP,
        "band_nu_ranges_cm_inv": BAND_NU_RANGES,
        "omega_background_mol_m2": OMEGA_CH4_BACKGROUND_MOL_M2,
        "script_git_hash": _git_hash(),
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        args.out,
        delta_omega=DELTA_OMEGA_GRID,
        amf=AMF_GRID,
        **{f"m_{key}": grids[key] for key in SPACECRAFT_KEYS},
        version="6",
        provenance=json.dumps(provenance),
    )
    print(f"Wrote {args.out} ({args.out.stat().st_size / 1024:.0f} KiB)")
    print(json.dumps(provenance, indent=2))


if __name__ == "__main__":
    main()
