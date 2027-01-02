<!-- docs/methane_methods.md — Phase 3 methane retrieval + quantification methods.
     The physics is implemented in packages/core/src/openearth/methane/. -->

# Methane retrieval and quantification — methods

OpenEarth's Methane Lab detects and quantifies anomalous methane point sources from
multispectral Sentinel-2 imagery, following the multi-band methods of **Varon et al. 2021**
(*Atmos. Meas. Tech.* 14:2771, "High-frequency monitoring of anomalous methane point sources
with multispectral Sentinel-2 satellite observations"). Everything science-critical runs on
plain NumPy arrays (offline unit-tested); Earth Engine only browses metadata, fetches chips,
and does bulk reductions.

## 1. Retrieval — MBSP and MBMP fractional signal

Methane absorbs in Sentinel-2's SWIR band **B12** (~2100–2280 nm) and, weakly, in **B11**
(~1560–1660 nm). The **Multi-Band Single-Pass** signal for one scene is

```
ΔR = (c · R12 − R11) / R11
```

where `R11`, `R12` are TOA reflectances and `c` is the zero-intercept least-squares slope of
R11 on R12, `c = Σ(R11·R12) / Σ(R12²)`, fit over the valid pixels. A methane plume depresses
R12, driving ΔR negative. `c` is **refit once** excluding pixels with `|ΔR| > 1σ`, so a real
plume cannot bias its own calibration (a plumeless fit is measurably biased — see
`test_mbsp_refit_recovers_c_that_plumeless_fit_biases`). A degenerate flat field keeps the
initial `c` rather than discarding every pixel.

MBSP alone cannot separate methane absorption from static surface structure (bright/dark
terrain shifts B12/B11 too). The **Multi-Band Multi-Pass** signal subtracts a reference
scene's ΔR to cancel that structure:

```
ΔR_MBMP = ΔR_target − ΔR_reference
```

Both chips are fetched on the **same** EPSG:4326 `GridSpec` (same bbox + scale ⇒ Earth Engine
resamples each scene onto the identical grid), so the subtraction is element-wise.

`retrieval.py` implements `mbsp`/`mbmp`; `fetch_chip` fetches B11/B12 plus B4/B3/B2 (RGB
context) via `computePixels`, refusing grids > 1024×1024 (a ~20 km cap at 20 m) and mapping
Earth Engine's fill (`-9999`, set with `.unmask`) to NaN. Sentinel-2 band ids are unpadded
(`B4`, not `B04`); the methane proxies pin L1C TOA (`COPERNICUS/S2_HARMONIZED`) per the
retrieval literature.

**Sampling model and co-registration.** The shared `GridSpec` is an EPSG:4326 lon/lat grid
with a **corner-origin affine**: `computePixels` reads `x0`/`y0` as the *top-left corner* of
pixel (0, 0), and Earth Engine samples each band at the resulting pixel **centres**,
`(x0 + (col + ½)·xscale, y0 − (row + ½)·yscale)`. This is not assumed — the live contract
probe `test_grid_affine_samples_at_pixel_centers` pins it to < 10⁻⁵° against
`ee.Image.pixelLonLat`, so a change in EE's affine semantics fails loudly instead of drifting
the georeferencing. EE reprojects each source scene onto that grid with its **default
nearest-neighbour resampling** (verified for the 20 m SWIR bands by
`test_b11_default_resampling_is_nearest_neighbor`: fetched at 10 m the bands show ≥ 40 %
adjacent-pixel duplication, at native 20 m almost none). The two passes are therefore aligned
*by construction*, not by an explicit warp, which makes MBMP registration quality a hierarchy:
a **same-orbit** reference (adjacent UTM tile, near-identical view geometry) resamples onto
essentially the same ground pixels and any residual half-pixel offset is common-mode across
target and reference; a **cross-orbit** reference incurs sub-pixel shifts from the differing
view angle; a reference from a **different UTM zone** can shift up to half a 20 m pixel per
band, because the two native grids are not co-registered before reprojection and each band's
NN choice can land on a different source pixel. The details of a detection say when its reference
comes from another orbit or tile. It is no warning any more (ALGO 16): such pairs are only 2 and
6 % noisier (§8.8).

## 2. Column conversion — the CH4 absorption LUT

The fractional signal ΔR is mapped to a methane **column enhancement** ΔΩ (mol/m²) through a
precomputed lookup table, `methane/data/ch4_lut_v6.npz`.

**Physics (`scripts/generate_ch4_lut.py`, run once with network):** layered Beer–Lambert band
transmittance, no scattering.

- The background column is **vertically resolved**: the US Standard Atmosphere 1976 split into
  16 equal-mass layers (well-mixed CH4 ⇒ absorber fraction = pressure fraction), each with its
  own absorber-weighted `(T_i, p_i)` and its own **HITRAN** Voigt cross section σ_i(ν) (HAPI
  `absorptionCoefficient_Voigt`, 0.005 cm⁻¹ grids spanning B11 ≈ 5946–6497 cm⁻¹ and
  B12 ≈ 4310–4812 cm⁻¹, ± 50 cm⁻¹).
- **Interfering absorbers (v4).** The background optical depth adds **H2O** and **CO2**:
  `τ_bg(ν) = Σ_i [Ω_CH4,i k_CH4,i + Ω_H2O,i k_H2O,i + Ω_CO2,i k_CO2,i]` (`k = N_A·1e−4·σ`), with
  CH4 background `Ω₀ = 0.65 mol/m²` (1875 ppb) well-mixed, CO2 well-mixed at **420 ppm** (a
  declared modeling constant; NOAA GML global mean ~423 ppm in 2024), and H2O from the **AFGL US
  Standard** profile (Anderson et al. 1986 — USSA 1976 is a *dry* atmosphere) integrated per
  layer (total column ≈ 14.2 kg/m² precipitable water). H2O/CO2 are HITRAN molecules 1/2, main
  isotopologues (same policy as CH4). The enhancement slab stays **CH4-only** — a plume adds
  methane, not water.
- **Solar weighting (v4).** The band weight is `w(ν) = SRF_b(ν) · E_ν(ν) · e^{−AMF·τ_bg}`, with
  `E_ν` the **TSIS-1 HSRS** solar irradiance (Coddington et al. 2021, via LASP LISIRD). The HSRS
  is per-wavelength, so its shape is converted to per-wavenumber with the **λ² Jacobian**
  (`E_ν ∝ E_λ·λ²`) *before* interpolation — λ² varies ~27 % across B12, so dropping it visibly
  reweights the band. The B11/B12 extracts are committed at `scripts/data/tsis1_hsrs_b11_b12.csv`
  and `scripts/data/afgl_us_standard_h2o.csv`.
- The plume **enhancement ΔΩ sits in the lowest 500 m** at that slab's absorber-weighted
  conditions (0.971 atm, 286.5 K) — the vertical placement Varon et al. 2021 assume in their
  100-layer reference model (the enhancement only produces signal where the background hasn't
  saturated the band). Both terms are slanted by the same geometric
  `AMF = 1/cos θ_sun + 1/cos θ_view`. Band signal
  `m_b(ΔΩ) = ∫ w e^{−AMF·ΔΩ·k_enh} dν / ∫ w dν − 1` with `w` above, using the ESA Sentinel-2
  spectral response functions (COPE-GSEG-EOPG-TN-15-0007 issue 4.0; `scripts/data/s2_srf_b11_b12.csv`),
  combined to `m_MBSP = (1 + m_B12)/(1 + m_B11) − 1`, computed **separately for Sentinel-2A, 2B
  and 2C** (their B12 SRFs differ enough to matter).
- **Sentinel-2C (v6, ALGO 18).** Issue 4.0 adds 2C and leaves the 2A and 2B curves of issue 3.2 as
  they were. 2C's B12 is centred at 2191.3 nm, between 2B (2185.7) and 2A (2202.4). The same
  methane gives 83 % of 2A's signal and 109 to 112 % of 2B's (ΔΩ up to 1 mol/m², all AMF), so 2C is a little less
  sensitive than 2A and a little more than 2B. v6 is v5 with 2C added: the generator
  reproduces the 2A and 2B numbers of v5 to 1e-9 or stops, and the file carries the committed ones bit
  for bit. The frozen mask table got 2C in the same way, with its own older physics ("mask-2").

The LUT tabulates `m_MBSP` over ΔΩ ∈ [−0.5, 6.0] (651 points; the top end raised from v2's 2.0
and v4's 3.0 so saturated super-emitter cores don't clip at the grid end) × AMF ∈ [2.0, 4.0] (9 points).
`conversion.py` loads it (cached), interpolates the forward curve along AMF, and inverts it
(monotonic `np.interp`, clamping ΔR outside the tabulated range to the grid ends). ΔXCH4 in
ppb is `ΔΩ / Ω_air · 1e9` with the dry-air column `Ω_air = 3.567e5 mol/m²`.

**Anchor (sanity-checked in `test_varon_anchor`, regression-pinned in
`test_v4_regression_pin`):** at AMF = 1/cos 40° + 1 ≈ 2.305 and a doubled background
(ΔΩ = 0.65 mol/m²), the v4 LUT gives `m_MBSP ≈ −0.0357` (S2A) / `−0.0268` (S2B) — still ~23 %
above Varon's published −0.029 / −0.022 in magnitude, with the correct S2A/S2B ordering. The
Varon anchor is kept only as a loose ±30 % sanity band; correctness is pinned against our own
generated reference (`V4_ANCHOR_*`, pasted from the npz, not estimated).

**Key result of Phase 3.5 Stage 3 (a refuted hypothesis).** The two spectroscopy gaps the
roadmap blamed for the ~25 % offset — interfering **H2O/CO2** and **solar-spectrum weighting** —
were added in v4 and turn out to be **minor**: they shrink |m| by only **~1.6 %** (v3 −0.0363 →
v4 −0.0357), leaving ~23 % of the Varon discrepancy **unexplained**. So the offset is *not*
dominated by those omissions; the remaining candidates are multiple scattering / aerosols
(entirely absent from our Beer–Lambert model), the site-elevation surface pressure P₀ baked in
at sea level, and deeper reference-model structural differences. v4 ships for physical
completeness and to make this finding checkable from the repo — **not** because it improves the
calibration (see §8.2: it is empirically indistinguishable from v3). Earlier LUT history: the
interim v2 (single Curtis–Godson layer) agreed with Varon to ~8 % by *error cancellation*
(evaluating the enhancement at half surface pressure understated its absorption, cancelling the
then-missing interfering-gas/solar effects); v3 removed that, and v4 confirms those effects were
small to begin with.

**MBMP inversion** is per-pass: `ΔΩ_MBMP = invert(ΔR_target; AMF_t, sat_t) −
invert(ΔR_ref; AMF_r, sat_r)`. Inverting each pass with its own AMF and spacecraft (then
subtracting the columns) is Varon's definition and handles mixed S2A/S2B pairs correctly.

## 3. Plume masking

**With a known source the source test decides (ALGO 19, §8.12).** The mask rule described below still runs, and its result is kept wherever the source test cannot be asked: without a source point, without a reference day,
or with too little data: on less than half of the 300 m around the source, on fewer than 500 pixels, or in an area under 1.4 km. With a source and a reference the run then carries the note `source_test_unavailable`. Otherwise (`source_plume.py`):

1. *Signal.* `ln B12` of the target is predicted by a robust linear fit over 5 km around the source, from the target's B11, B8A and visible bands, the median of the reference days and the B12/B11 ratio of each
   of them. The signal is predicted minus observed, so gas is positive. Lit flares are left out, on a reference day with the glow around them.
2. *Test.* The signal over its local noise is compared with 96 templates: a widening, fading plume minus the ground beside it, in 16 directions, 3 lengths (200 m to 1 km) and 2 widths, starting within 60 m of the source. Each answer is
   counted in spreads of the same template over the scene. A direction off the wind costs 0.7 at 60° and more beyond, and half of the best answer 60° or more away is taken off, because a shore or a field answers in every
   direction. Below 2 m/s the wind direction counts less, and the other directions are then those 60° or more from the best answer, not from the wind. So the score of a plume more than 60° off the wind jumps at 2 m/s: from there on
   half of its own answer is taken off. The test of §8.12 was made with that jump, so it stays.
3. *Decision.* A plume from a score of 4, or of 3 where the mask rule marks the source too. A mark at the source without that is dropped (`source_mark_rejected`). A mark elsewhere stays, with its warning. If a plume is found
   but nothing of it reaches the chosen kσ, the source gets no rate either (`source_plume_not_outlined`).
4. *Outline and rate.* Pixels 2σ above the scene in the smoothed signal, where the best template can reach. The signal is inverted once, at the target's air mass and with its satellite's curve, and goes into the same IME (§4).
   Because no image is inverted on its own, ground that is too bright for the table (`blind_ground`, §7) does not weaken the plume.

`result_json` then has `mask_domain: "source_signal"` and the `source_score`.

**The mask rule.**

The plume footprint is thresholded on the **ΔΩ field from a frozen canonical inversion**
(`ch4_lut_mask.npz`), *decoupled from the reporting LUT*. This makes the footprint **invariant
to a reporting-LUT recalibration** — v3→v4 changes the retrieved columns and IME but never which
pixels are called plume (see §8 and the invariance test `test_footprint_invariant_under_lut_swap`).
The mask LUT is a pinned snapshot and is bumped only to *deliberately* move masks, never
alongside the reporting LUT.

Why a frozen inversion rather than the LUT-independent ΔR field (the natural first idea):
masking on raw `−ΔR` was tried and rejected — for MBMP it reintroduces surface-structure
sensitivity (the raw ΔR difference does not cancel co-clamped structure the way the per-pass
ΔΩ difference does) and *displaces* the mask off the source (§8). The per-pass inversion is what
actually localises the plume, so the mask keeps it — just with a fixed inversion.

`plume.py` thresholds the **positive** enhancement tail of that ΔΩ field at `k·σ`, where σ is a
robust background estimate (`1.4826 · MAD`, NaN-aware). It optionally applies a 1-px
`binary_opening` (removes speckle), labels connected components with 8-connectivity, drops
components below `min_area_px`, and keeps the component(s) intersecting a 7×7 window around a
supplied source pixel — or, failing that, the component holding the peak enhancement. No plume
above threshold is a valid, empty result (not an error). The mask is vectorised to an EPSG:4326
MultiPolygon outline (`rasterio.features.shapes`; pixel-cornered, unsmoothed).

**Source link (ALGO 8).** The opening deletes anything thinner than 3 px, and the narrow start of a
plume often is. On Varon et al.'s own 2019-11-20 scene a 129-px component touches the source before
the opening; afterwards the nearest piece is 200 m away, and ALGO 7 reported a blob 4.5 km off
instead. So when no opened component meets the source window, the selection now keeps the opened
components that the *un-opened* threshold field (8-connected) joins to that window, and only then
falls back to the peak blob. The footprint stays the opened one, so the thin trail itself adds no
mass. Runs without a source point are unaffected. Up to ALGO 13 such a mask was flagged
`source_linked_mask`; on real scenes links turned out as good as direct hits (§8.8).

On synthetic plumes a link is weaker evidence than a direct hit. With WRF-LES plumes (§8.3) injected into real plume-free
pairs (1,305 placements per rate):

| injected rate (t/h) | 0 | 3 | 5 | 8 | 12 | 20 |
|---|---|---|---|---|---|---|
| direct hit at the source (%) | 6.8 | 24.9 | 42.3 | 58.4 | 69.6 | 78.7 |
| added by the link (points) | 5.3 | 4.3 | 3.3 | 2.3 | 1.6 | 1.0 |
| of which overlap the injected plume | 0 | 0.89 | 1.26 | 0.96 | 0.96 | 0.74 |

So a link is chance in about 80 % of cases at 3 t/h and 25 % at 20 t/h. Two simpler rules were
rejected: accepting speckle with no solid piece puts false hits at the source of a zero-release
control, and widening the window to ±200 m raises the chance hit rate at random points from 7.6 % to
17.0 % (the link: 10.9 %).

The source pixel is the one that *contains* the source point (`floor`); up to ALGO 7 it was rounded,
which could pick the neighbour, half a pixel off.

The **mass** (IME) and the retrieval-noise bootstrap use the *reporting* ΔΩ (mol/m²):
`ime.quantify` sums the reporting ΔΩ over the mask, and the bootstrap samples the off-plume
reporting-ΔΩ population. There are therefore two distinct σ's — the mask-threshold σ on the
frozen-LUT field (`sigma_mask`) and the retrieval-noise σ on the reporting field
(`sigma_noise_delta_omega`); `result_json` names them separately, and
`mask_domain: "frozen_lut_delta_omega"` records the choice (`"source_signal"` where the source test drew the outline).

**How small the masks are, and what that does to the rate** *(measured 2026-12-31, not fixed).* On 156 UNEP
plumes outside the calibration set, a mask that finds the plume covers a median 11 % of UNEP's outline. That
does not make the rate low by itself, because IME and L shrink together. Synthetic plumes of known rate, added
to real plume-free fields, come out at 0.97 to 1.08 of the true rate from 5 to 40 t/h, with a log-scatter of 0.09
to 0.30; at 3 t/h the ones that are found read about 1.5 times too high. So the small mask costs precision, not
accuracy. Against UNEP's own rates the 39 found plumes have a median ratio of 0.97 (log-scatter 0.17), but 0.74
for the 19 at ≥ 5 t/h and 1.14 below. Part of that split is selection (splitting on a noisy published rate), part
may be a real difference between the methods. The bigger limit is detection: of 56 plumes at ≥ 5 t/h, 34 % are found.

## 4. Quantification — IME + Monte-Carlo uncertainty

Emission rate follows the Integrated Mass Enhancement mass balance (Varon et al. 2021):

```
Q = U_eff / L · IME
```

- `IME = Σ_mask ΔΩ · A_pix · M_CH4` (kg), the integrated methane mass over the plume mask.
- `L = √(n_px · A_pix)` (m), the characteristic plume length.
- `U_eff = 0.33 · U10 + 0.45` (m/s), the LES-calibrated effective wind (Varon et al. 2021,
  Sect. 3). U10 is the ERA5 10 m wind sampled at the scene's overpass time (`sample_wind_at`
  at t and t ± 1 h, ERA5-Land with a global-ERA5 water fallback).

Uncertainty is propagated by a **seeded Monte Carlo** (n = 500, `np.random.default_rng`),
jointly perturbing four terms per draw:

1. **Mask/threshold jitter** — `k` drawn uniformly from `{1.5, 1.75, 2.0, 2.25, 2.5}`; the
   mask/IME/L for each k are precomputed once (5 labelings, not 500). When the reported mask is
   anchored at the source, a k that finds nothing there contributes no draw (ALGO 8). Before, the
   selection fell back to the chip's peak blob for that k, so the band mixed two different objects.
   The reverse holds too: when the reported mask is the peak fallback (`source_not_in_mask`), every k
   follows the peak rule, so a lower k cannot switch to a fainter blob at the source. The rate of such
   a run is the one it would have without a source point.
2. **Wind** — `U10 ~ Normal(U10, σ_u10)`, truncated at ≥ 0.1 m/s.
3. **Retrieval noise** — a bootstrap of the off-plume ΔΩ population (σ recomputed excluding the
   mask, so the plume can't inflate its own error), summed into the IME.
4. **Mass-balance model error** — a multiplicative `Normal(1, 0.15)` factor on Q.

The reported Q is the MC median; the band is the MC standard deviation; percentiles and a
histogram feed the UI. Same seed ⇒ bit-for-bit identical estimate.

**At a known source the Lab shows a measured range in place of this band (ALGO 20, §8.13).** The four terms leave out most of the error there, which comes from the outline and from ground that
darkened along with the gas, and grows with the rate. The Monte Carlo is still run and stored.

### Error budget — literature vs modeling choices

| Term | Value | Source |
|---|---|---|
| `U_eff = 0.33·U10 + 0.45` | — | Varon et al. 2021, LES calibration (literature) |
| `SIGMA_U10_FLOOR_MS` | 1.5 m/s | **our modeling choice** — a reanalysis 10 m wind error floor (Varon's GEOS-FP-vs-mesonet residuals aren't reproducible here) |
| `IME_MODEL_SIGMA_FRAC` | 0.15 | **our modeling choice** — multiplicative mass-balance model error (Varon's LES hold-out isn't reproducible here) |

Honest, documented constants beat fake rigor; both are declared in `methane/constants.py`.

## 5. Tier-1 screening (S5P/TROPOMI)

`tropomi.py` screens a region for persistent XCH4 enhancement before spending Sentinel-2
retrievals: a per-pixel median background over `[start − background_days, start)`, then each
ISO week's mean minus that background reduced over a `cell_deg` cell lattice (one `reduceRegions`
per week). A cell-week is *flagged* when its enhancement exceeds `sigma_thresh × robustσ` of all
cell-weeks; cells are scored `mean_enh / σ` and the top-N returned with persistence counts.

## 6. Validation — reference cross-match

`validation.py` ingests public inventories (IMEO, SRON) from a tolerant CSV or a GeoJSON of
Point features (alias-mapped columns, t/h → kg/h). A detection is cross-matched by haversine
distance and time:

- **confirmed** — a reference event within 15 km **and** ± 14 days,
- **plausible** — within 15 km **and** ± 60 days,
- **unvalidated** — otherwise.

`contradicted` is never assigned automatically (event lists prove presence, not absence — that
is a human PATCH only).

**UNEP's published plumes in the Lab (`unep.py`, 2026-12-31).** UNEP-IMEO's MARS-S2L table lists 5964 plumes
that its analysts confirmed in single Sentinel-2 or Landsat images, from 439 sources. The Lab uses it in two places:

- **Source positions.** A source picked on the map becomes the source point of a run, exactly as if it had
  been typed in. Nothing else from the table enters a run: a test forbids every other methane module to import
  `unep.py`.
- **The same image, side by side.** For a finished run the Lab looks up UNEP's plumes for the same datatake whose
  source lies in the analysed area. It draws the outline and shows both rates and the two overlaps used in the
  calibration (§8 item 7). With no overlap, the two rates are not about the same object, and the Lab says so.

This is a second analysis of the same image, so it is not independent evidence as EMIT is (§10), and it
sets no verdict. The table lists confirmed plumes only, does not say which images were looked at without
finding one, and its Sentinel-2 images end on 2024-12-30: no entry never means "no plume". For four calibration events the overlaps shown equal the frozen baseline v5.4.

The data is CC-BY-NC-SA 4.0 ([dataset](https://huggingface.co/datasets/UNEP-IMEO/MARS-S2L), described in
[arXiv:2511.21777](https://arxiv.org/abs/2511.21777)). The table and its outlines are downloaded to `data_dir/mars_s2l/`
when the layer is first switched on, and are never committed. Position, time, rate and wind of 139 of its plumes
are in this repository as calibration events (§8.10).

## 7. Limitations

- **With a known source** *(ALGO 19, measured in §8.12)*: about four in ten of UNEP's plumes of 2 t/h or more are still missed, 7 % of plume-free days get a mark at the source, most of them without a warning, and the rates read
  28 % above UNEP's in the median, those of 20 t/h and more far more (half of UNEP's rates there are below 0.4 times ours). Since ALGO 20 such a rate has a range that holds UNEP's rate about as often as it says (§8.13). It is no interval around the true emission. Finding nothing does not prove that a source is quiet.
- **No scattering / single-scene surface heterogeneity** — MBSP has no reference to cancel
  static surface structure, so bright/dark terrain produces false positives; MBMP needs a
  genuinely plume-free reference.
- **Reference selection is sensitive** — for scenes sharing one orbit, the nearest candidate is
  the *same overpass* (adjacent UTM tile, Δt ≈ 0) and images the same plume; `pick_reference`
  excludes it (`min_days`), but the best different-date reference still varies with surface
  conditions (see the reproduction table). A *continuous* source (e.g. the Hassi Messaoud
  blowout) has no in-period plume-free reference at all, so single-scene MBSP is used there.
- **Detection floor — now measured, not asserted** *(Phase 7)*. Running the *identical*
  `analyze` on seeded, presumed-plume-free scene pairs at each seeded site gives an empirical
  per-site noise floor (median of the detected noise Q). It is site-dependent and higher than
  the old "1–5 t/h" guess: **~6.6 t/h** at the best arid site (Hassi Messaoud, 5/5 pairs
  "detected"), **~30–48 t/h** over more heterogeneous terrain (Basra 29.8, Permian 32.4,
  Galkynysh 42.2, Four Corners 47.8), with a **pooled global floor of 24.6 t/h**. Only
  Upper Silesia produced nothing on all five pairs; **27 of 35 plume-free pairs (~77 %) yielded
  a quantifiable component** at default settings — i.e. a "detection" near the floor is as
  likely to be retrieval noise as signal. Frozen at `packages/api/.../data/noise_floor_v1.json`
  and shown for the site before a run. Up to ALGO 13 every detection below it was also marked
  `below_noise_floor`; that said nothing about the detection (§8.8). At recurrent emitters
  the floor also absorbs real residual emission, so it is an **upper bound** on trustworthiness
  (the conservative direction).
  *Update (2026-12-30), v3 (`noise_floor_v3.json`, 26 of 35 pairs, pooled floor
  25.4 t/h; v2 gave 22.0 from 28 pairs).* The same 35 targets, but the reference picker has since
  stopped returning tile copies of one overpass (§7.1), so 15 pairs use another reference. Per site,
  v2 → v3: Hassi Messaoud 6.2 → 23.8, Korpezhe 10.7 → 16.4, Four Corners 44.0 → 33.1, Upper Silesia
  35.4 → 32.2, Permian 29.0 → 29.7; Galkynysh (11.8) and Basra (16.6) unchanged. So Hassi Messaoud is no
  longer a low-floor site. The ALGO 8 changes themselves move none of the 35 runs, which give no
  source point. Four more pairs moved although both scenes are the same as in v2: three Permian ones
  by ≤ 2.5 % and Basra 2023-04-20 from 6.1 to 4.5 t/h (62 → 9 px). The retrieval code they run through
  did not change, so upstream Earth Engine data drift is the likely cause (as in §8, item 5); not
  proven. With five pairs per site, one pair can move a site's floor by this much.
  *Update (2026-12-31), v4, now served (`noise_floor_v4.json`, ALGO 9, 26 of 35 pairs, pooled floor
  23.1 t/h).* The pixel check of references (§7) moves 7 of the 35 pairs to another day; the other 28 are
  identical. Four Corners 33.1 → 19.6 (one pair had read 88.9 t/h against its old reference),
  Basra 16.6 → 15.7, Upper Silesia 32.2 → 41.1; the rest unchanged. In three of the seven no candidate
  passed, and the pair carries `reference_mismatch`.
  *Update (2026-12-31), v5 beside v4 (`noise_floor_v5.json`, ALGO 15, composite reference, the same 35 targets).* The Lab
  shows the floor of the reference that a run will use: v4 for one reference, v5 for the composite. The pooled floor falls from 23.1 to
  17.3 t/h, but 29 instead of 26 of the 35 scenes "detect" something. Over the 26 scenes with a rate in both, the median ratio is 0.70. Per site, v4 → v5:
  Korpezhe 16.4 → 6.0, Hassi Messaoud 23.8 → 5.8, Permian 29.7 → 20.8, Upper Silesia 41.1 → 24.7, Basra 15.7 → 16.0, Four Corners 19.6 → 20.7,
  Galkynysh 11.8 → 454. The last one is the median of two scenes (78 and 830 t/h); v4 had only one there. In the 830 t/h scene the five days, all
  10 to 50 days later, agree with each other and the target differs from them over a large area. These runs give no source point, so they
  report the strongest blob of the chip. *Do not read a rate at Galkynysh against this floor:* nearly every real plume lies below it.
  The Lab says how many scenes a floor rests on.
  *Update (2027-01-01), v6 instead of v5 for the composite (`noise_floor_v6.json`, ALGO 17, the same 35 targets).* Without the days that fail the
  pixel check (§8.9) the pooled floor is 15.7 instead of 17.3 t/h, and 27 instead of 29 scenes "detect" something. 16 of the 35 use other days, 9 of them
  a single one; the rates of the other 19 are identical. Per site, v5 → v6: Galkynysh 454 → 78 (the 830 t/h scene marks nothing any more, so this is one
  scene), Permian 20.8 → 10.1, Four Corners 20.7 → 18.1, Upper Silesia 24.7 → 40.3 (one scene instead of two), Basra 16.0 → 15.9, Korpezhe and
  Hassi Messaoud unchanged. The warning about Galkynysh still holds: UNEP lists no plume within 50 km of it, and the highest of
  its 187 within 150 km is 49 t/h.
- **Borrowed IME wind coefficients — an unquantified transfer systematic (F6).** The effective
  wind `U_eff = α·U₁₀ + β` uses α, β from Varon et al. 2021, which were LES-calibrated against
  *their* plume mask (p95 threshold + median filter). Ours is a different estimator (`k·σ`
  threshold + morphological opening + connected-component selection, §3), so the mask geometry
  the coefficients were tuned to is not the mask we integrate over; the resulting bias is a
  systematic we **declare but do not quantify**. We deliberately did *not* adopt Varon's p95
  mask to "match" the coefficients — the decision-box rationale (our mask is decoupled from the
  reporting LUT and validated against the seeded source) is recorded in the Phase 7 plan; a
  dedicated mask-calibration study is the proper fix.
- **Reference contamination at recurrent emitters.** A persistently active source may have *no*
  in-period plume-free acquisition, so the "reference" itself carries a plume and MBMP
  over-subtracts. (libya-sirte used to be the example here; its low rate came from a reference
  tile that does not cover the source, §8 item 7.) This is flagged
  (`possible_reference_contamination`) rather than silently biasing the rate. The **composite
  reference** (§7.1), the automatic choice since ALGO 15, answers the *intermittent* case: a plume on one or
  two of its days is outvoted. It finds more of UNEP's plumes than one reference (§8.7). A source that emits
  on most days still contaminates it.
  *Correction (2026-12-30):* until this date the flag ignored **where** the enhancement was: any
  blob above k·σ anywhere in the reference chip set it. Nearly every real chip has one, so it fired
  on 11 of the 12 quantified MBMP events of baseline v5.2 and carried no information. It now needs
  the enhancement at the source (±60 m), or at the reported plume's peak when no source is given;
  with neither (no source, no plume) any enhancement still counts. Check on 15 S2CH4 base-scene ×
  plume-shape pairs (§8.3; true source given): with the plume-free scene as reference the old rule
  fires 15/15, the new one **0/15**. With the same plume left in the reference it fires 10/15 at
  20 t/h (all Hassi and Korpeje, no Permian) and 3/15 at 5 t/h. So a missing flag does **not**
  certify a clean reference: what a single pass cannot detect, it cannot flag. At an *arbitrary*
  position in the plume-free scenes it fires by chance 4 % (Korpeje), 10 % (Hassi) and 28 %
  (Permian) of the time. Rates and masks are unaffected; flags stored in the frozen baselines,
  the noise-floor files and existing detections predate the change. A reference whose enhancement is
  only *linked* to the source (§3) does not set the flag.
  *Since ALGO 16* it is raised only without a source point, where it means a lookalike more often than a
  recurrent plume, and only when something is marked: without a source and without a mark it came up on nine in ten
  runs. At a given source it came up as often with a clean reference as with a plume in it (§8.8).
- **A bad reference spoils the run (`incomplete_reference`, `reference_mismatch`, ALGO 9).** The
  picker knew a scene only by its metadata: the cloud percentage of the whole 110 km tile, and no
  word on whether the tile covers the chip. Three calibration events were pinned to such scenes
  (§8.2). `evidence.reference_quality` now compares the pixels with the target:
  - *Coverage*: the reference has data for ≥ 95 % of the target's pixels. Outside its tile or swath a
    scene reads 0, not NaN, so testing for finite values is not enough.
  - *Match*: at most 12 % of the shared pixels look different. A pixel does when B11 changed by more
    than ±30 % relative to the scene *and* by more than 0.05 (snow and water are so dark in B11 that
    noise alone passes a relative test), or when B2 changed by more than 0.10 (a chip that is all
    cloud has no clear part left to compare with).
  - With a source point, the 2 km around it must pass on its own.

  A single automatic reference is the first of the five best-ranked candidates that passes. If none does, it
  takes the least bad one, the one that matches the largest share of the target's pixels, and sets the
  flag. A pinned reference is always used and only flagged. A composite leaves out each of its days that fails
  (ALGO 17, §8.9), and the finished median is compared with the target once more. The days looked at and rejected are stored in
  `skipped_references`, also where the composite gave way to one day, and the Lab lists them. In ALGO 15 and 16 only the finished median
  was compared: two clouded or changed days of five were outvoted, three were not.

  *How it was checked.* Scene pairs from sites unrelated to the calibration were labelled by eye from
  the images before scoring: *bad* where cloud, shadow or snow hides part of one image, *good*, or
  *unclear* where the images did not settle it (thin haze, partial snow). Unclear pairs count neither way.

  | Set | Pairs | Bad ones rejected | Good ones rejected | Unclear ones rejected |
  |---|---|---|---|---|
  | thresholds set on it | 39 | 12 of 13 | 0 of 23 | 1 of 3 |
  | scores seen while choosing, so not independent | 50 | 20 of 23 | 0 of 19 | 3 of 8 |
  | fresh, ten further sites | 40 | 15 of 17 | 0 of 21 | 0 of 2 |

  Both misses in the fresh set have cloud over about a tenth of the chip. On 440 UNEP scenes the check
  passed over the first choice 37 times. By eye nearly all of those references are clouded, shadowed,
  snowed over or cut off; in a few cases it is the target that is clouded or hazy, and then no
  reference helps.
  The ML scan still takes the first-ranked reference unchecked, as its training data did.
- **Blind ground (`blind_ground`, ALGO 10).** Each pass is inverted on its own, and the LUT ends at
  ΔΩ = −0.5 mol/m², which is a ΔR of +0.023 to +0.046 depending on spacecraft and view. Ground whose
  B12/B11 is just 3 % or so brighter than the scene's fit clips in both passes, and the difference is
  exactly 0. A plume above it shows only the part that brings the pass back into the LUT: on ground
  6 % too bright (Sentinel-2A, AMF 2.3) a column of 0.3 mol/m² vanishes and one of 1.2 reads 0.6. On
  312 UNEP scenes more than a fifth of the ground within 1 km of the source is blind in 44. On five
  the noise level itself is 0 and nothing can be found at all, among them a plume published at
  218 t/h. The flag fires above 20 %. It states that fact and is no warning: at this cut plumes were found about as often with it as
  without (§8.8). It also fires when a pass has no
  usable pixel at all around the source. Since ALGO 19 it concerns the mask rule only: at a given source the plume is measured on one
  relative signal (§3), and over such ground a synthetic plume reads the same as elsewhere. An obvious fix, inverting the ratio of the two passes once so
  that fixed ground cancels first, was tried and not adopted (§8.5).
- **Changed ground reads as methane (`surface_change`, ALGO 8).** MBMP assumes the ground is the same
  in both scenes. After the Karaturun blowout it was not: burnt ground gives rates of hundreds of t/h
  (§8.4). `evidence.surface_change` measures it in B8A and B11, which methane barely affects: the
  median ln(target/reference) inside the mask minus outside it, the larger magnitude of the two
  bands. Above **0.10** the run is flagged and the number is stored. The cut was chosen on the
  test-set and calibration scenes, where every Karaturun mask reads 0.11–0.53 and the 12 other runs
  with a solid mask at a confirmed source read at most 0.07. On five Karaturun dates not used for that choice (2023-07-04,
  07-09, 08-08, 08-13, 09-27; reference 2023-05-25) it fires on **4 of 5**; 07-09 reads 0.07. Limits:
  - It is a warning, not a veto. On the blowout day the flag is set although the rate (54.5 t/h)
    agrees with the published 63.3.
  - MBSP has no reference, so nothing is checked there: Karaturun 2023-07-14 MBSP (387 t/h) stays
    unflagged.
  - It also fires on 15 of 26 plume-free "detections", which is useful but was not its purpose.
- **Sentinel-2C is less well tested (§8.11, §8.12).** With a source point it finds as many of UNEP's plumes as 2A and 2B (61 %), but its rates read further above UNEP's (29 against 16 %). With the mask rule alone it found fewer (40 against 46 %). The
  automatic choice may compare a 2C image with a single 2A or 2B day, never the other way round. A 2C day pinned by hand for a 2A or 2B image is allowed, and the Lab says what was measured about it.
  Any other spacecraft is refused, as target and as reference, and so is 2C with an older table set in `OPENEARTH_LUT_PATH`.
- **ERA5 vs local wind** — reanalysis 10 m wind is coarse (~11 km, hourly); U_eff error
  dominates the budget for slow, well-defined plumes.
- **LUT physics, and the ~25 % Varon-anchor offset (still a hypothesis).** The forward model is
  CH4-only Beer–Lambert with resolved vertical structure (layered US Std Atmosphere background,
  500 m enhancement slab) but no multiple scattering or aerosols. A ~25 % offset against the
  Varon anchor persists, and its cause is **not settled**: two candidate explanations have now
  been tested and neither closes it — v2's single-effective-layer curve was refuted (§ LUT
  history), and v4/v5's addition of interfering H₂O/CO₂ absorbers + TSIS-1 solar-spectrum
  weighting moved the calibration aggregate by only **~1.6 %**. So "attributable to spectral
  omissions" is a *hypothesis with two refuted predecessors*, not a conclusion. Practically, the
  Phase 7 noise floor reframes its weight: a ~25 % column bias is second-order next to a
  detection floor of tens of t/h at most sites. The LUT also bakes in sea-level surface pressure
  — sites at significant elevation are biased.
- **Plume mask is now invariant to reporting-LUT recalibration** *(resolved in Phase 3.5)* — the
  `k·σ` threshold operates on the ΔΩ field of a *frozen* canonical inversion (§3), so a change to
  the reporting LUT (v3→v4) no longer moves the footprint; only the reported ΔΩ *columns* (and
  hence IME/Q) change. Enforced bit-identically by `test_footprint_invariant_under_lut_swap`.
- **Source localisation partly rides on the S2A/S2B inversion difference** — for mixed-spacecraft
  MBMP pairs (S2A reference, S2B target), the per-pass inversion maps near-equal ΔR (ΔR_t ≈ ΔR_r)
  to a non-zero ΔΩ difference because the S2A and S2B LUT curves differ, contributing to *where*
  the ΔΩ-domain mask places the plume. This affects the shipping Phase 3 masks as well; it is why
  raw-ΔR masking (which lacks this signal) displaces the mask off-source, and one reason the
  calibration scatter (§8.2) is wide.
- **Lit flares corrupt the SWIR retrieval; unlit flares are the venting problem** *(Phase 9)*. A
  working *lit* gas flare combusts most of its methane, so its danger to us is not the residual CH4
  but the intense SWIR **thermal** emission that corrupts the B11/B12 retrieval — and a lit→unlit
  **transition** between the target and reference scenes can mimic a plume at the stack. Flares are
  also worse emitters than assumed (fleet-average destruction efficiency ~91 %, not the nominal
  98 %, once unlit and malfunctioning flares are counted — Plant et al. 2022, *Science*,
  doi:10.1126/science.abq0385); the methane escapes mostly from the *unlit* ones (Irakulis-Loitxate
  et al. 2022, *Environ. Sci. Technol.* 56:2143). We flag lit flares with the **Normalized Hotspot
  Index** (Marchese et al. 2019, *Remote Sens.* 11:2876), which is defined on
  TOA **radiance** L; on our reflectance chips L_i = ρ_i·E_i·cos(SZA)/(π d²) shares the cos/πd²
  factor across bands, so the *sign* conditions translate exactly — `NHI_SWIR > 0 ⇔ ρ12·E12 >
  ρ11·E11` (ρ12/ρ11 > E11/E12 ≈ 2.881 S2A / 2.816 S2B) and `NHI_SWNIR > 0 ⇔ ρ11·E11 > ρ8A·E8A`. This
  is **our documented adaptation** of NHI to reflectance chips: we replace the reference
  implementation's absolute radiance floor with a declared reflectance floor (ρ12 ≥ 0.01), require
  the ρ8A/ρ11 entering the sign conditions to be **non-negative** (reflectance is physically ≥ 0;
  negative numerical artifacts — L1C DN offsets in dark pixels, simulation noise — would satisfy a
  sign condition trivially), and dilate the hot set 1 px. The hot pixels are dropped from the calibration (`exclude` + robust-σ refit) and
  NaN-ed before inversion (`n_hot_*` and `flare_distance_m`, shown as a note; no flag since ALGO 16, §8.8). The audit's
  reflectance shorthand "(B12−B11)/(B12+B11) > 0" is **wrong** (it fires on ordinary bright soil) and
  is not implemented.
- **B11/B12 are spectrally aliased, and ratios amplify it** *(deferred)*. The two SWIR bands overlap,
  so surface structure leaks into the band ratio the retrieval rests on (Ehret et al. 2022, Fig. 6);
  a σ ≈ 0.7 px anti-alias pre-blur is a documented mitigation but it passes through the frozen
  train/serve channel seam (§9.3), so it is **deliberately deferred to an ML-retrain phase** (its own
  ALGO bump + noise-floor re-freeze). The S2CH4 benchmark (§8.3) is the instrument that will measure
  it.

### 7.1 Composite reference — the automatic choice since ALGO 15 (2026-12-31)

The default MBMP reference (`reference_mode="composite"`). Instead of
one reference chip it fetches up to **k = 5 same-orbit, same-spacecraft** reference chips and
takes their **per-pixel median** upstream of an unchanged retrieval. *Since ALGO 17* a day that fails the pixel check of §7
(clouded, changed or incomplete here) is left out of the median; the evidence is **§8.9**. It is not replaced by a day further away.
Fewer than 3 days left falls back to a single day, flagged `composite_reference_unavailable`: the search of §7 among the five best-ranked days. This
happened in 166 of the 1,478 scenes of §8.9. A day is not downloaded twice for that; the fallback fetched 1.5 more images on average there. In 3 of
the 166 a day of the composite had passed but stood below those five (nearer days of the other satellite or of another orbit can rank higher), and the
run used a day that fails, two of them only just, with the warning. Preferring the day that passed was tried in review on these opened scenes and left out: no mark at a
source changed, and two marks elsewhere rose above 100 t/h (one at 10 km, one at 5 km). A reference scene the user pins is used alone, as before;
`reference_mode="single"` asks for the best-ranked single scene.

It was opt-in from Phase 8 until it passed the test in **§8.7**, which is the evidence for the default. The A/B further
down is void and kept only as a record. A run fetches up to six images instead of two or a few more, and up to eleven when it falls back to a single
day (median 7). On five opened scenes at 10 km it took 18 to 57 s (median 36 s) instead of 8 to 20 s (median 10 s).

**Repaired on 2026-12-31 (ALGO 12).** Until then each band was medianed on its own, so a pixel could get B11 from
one day and B12 from another. The retrieval reads the ratio of the two, and on 60 plume-free UNEP scenes this made
the background *noisier* than one reference: the shape test's noise was 1.20 times that of the single reference
(median). B12 is now rebuilt from the median B12/B11 ratio, and the factor is 0.73. Composite results from before
ALGO 12 should be run again. Where a member covers only part of the area, its empty pixels are left out and its overall
level is taken on the ground all members see; otherwise the composite gets a step at the member's edge (0.3 to 2.4 % of
the ratio on synthetic chips). That part was added in review, after the runs behind 0.73 and §8.6.

- **Why a median.** Its 50 % breakdown point is the whole idea: an intermittent plume must
  contaminate the *same pixels in half the members* to survive into the background, whereas the
  single-reference design fails on one bad pick. Reference noise also drops ≈ √k for the
  homogeneous case.
- **Hard constraints, not soft penalties.** `pick_reference_set` requires the same relative orbit
  **and** spacecraft — the LUT is per-spacecraft and the median is only meaningful over a fixed
  viewing geometry; averaging across mixed geometries/SRFs would smear physics, not noise. (The
  single picker uses soft penalties because it must always return *something*; the composite has a
  single-reference fallback instead.)
- **Median-AMF approximation.** The reference pass inverts with the **median member AMF** — the
  members span ±120 d and the solar zenith drifts, so this is a declared approximation. Members'
  AMF max−min beyond one LUT grid step (`AMF_SPREAD_MAX = 0.25`, the 0.25-wide AMF interpolation
  grid) flags `composite_amf_spread`. The result records every member's `{scene_id,
  days_from_target, amf}` and the spread.
- **This is our own declared design, not the literature's.** Varon et al. 2021 use **one**
  reference observation per Sentinel-2 MSI for all multi-pass retrievals and explicitly name the
  persistent-emitter gap without solving it ("It may be challenging to identify a plume-free
  satellite pass when monitoring persistent methane sources"). The literature's *recurrent-
  monitoring* machine is **Ehret et al. 2022** (EST 56:10517) — a per-pixel linear projection of
  the current log-band-ratio onto the previous T−1 = 29 dates with two-step outlier-rejecting
  regression — which is **not** a median composite and needs co-registration + a long series. That
  regression background is the documented upgrade path (§7 "Reference contamination"; roadmap D10),
  not what ships here. The median composite is literature-adjacent, our own.

**A/B evidence (recorded, never a fitting target).** One live run in composite mode vs the frozen
single-reference `calibration_baseline_v5.json` (same events, MC seed 0, n = 500, LUT v5):

| aggregate | single (v5 baseline) | composite | Δ |
|---|---|---|---|
| slope through origin | 1.105 | 1.962 | +0.857 |
| median ratio | 0.996 | 0.955 | −0.041 |
| log scatter | 0.441 | 0.425 | −0.016 |
| Theil–Sen slope | 0.124 | 0.168 | +0.044 |
| Spearman ρ | 0.088 | 0.070 | −0.018 |
| n quantified | 13 | 12 | — |

Hypotheses were fixed *before* the run (plan-recorded); outcomes either way:

- **libya-sirte's ratio rises toward 1 → refuted.** 1.72 → **1.76 t/h** (published 14.7), still
  `possible_reference_contamination`. This is the decisive finding: a *recurrent* emitter's nearby
  same-orbit scenes are themselves contaminated, so >50 % of the members carry the plume and the
  median stays contaminated — the 50 % breakdown point buys nothing when the contamination is
  persistent. The composite helps the *intermittent-contamination* case, not this one.
- **homogeneous-site scatter drops → weakly supported.** log scatter −0.016 (marginal).
- **no expectation on Spearman → confirmed flat** (−0.018).

The slope worsens because Korpezhe blows up (10.95 → **162 t/h**): its documented single reference
is a hand-picked plume-free scene, and dropping it for the auto-selected composite members (which
share Korpezhe's contamination) is strictly worse. Net: composite mode does **not** universally
improve calibration and does **not** rescue the persistent-emitter case it was aimed at — which is
exactly why it ships **opt-in, default-off**, with no promotion to default and **no baseline v6**
this phase. Promotion + the v5.1 event re-curation (roadmap D12) is one future decision to make
with this evidence in hand. The ML scan deliberately stays single-reference (channel parity with
training, §9.4).

**Correction (2026-11-14) — the A/B above did not test the composite as designed.** A
reference-selection bug, fixed on branch `v2/methane-lab-bugfixes`, corrupted the member sets.
Where an ROI touches more than one MGRS tile (UTM-zone overlaps, tile edges), the S2 L1C catalog
lists each acquisition once per tile — same datatake, timestamps < 1 s apart.
`pick_reference_set` did not collapse those copies, so "k = 5 members" could be 2–3 overpasses
counted 2–3 times each, mixing tiles (`cross_tile_reference`). That voids the 50 % breakdown
argument the experiment was testing: a plume on 2 dates can fill 4 of 5 members. Recomputing the
Phase-8 member sets offline from the live catalog (same ±130 d window and 90 % cloud listing as
`analyze`; selection only, no retrieval) for the 14 MBMP events:

| event | overpasses behind the "5 members" |
|---|---|
| libya-sirte-2020-01-21 | **2** |
| permian-2023-09-27 | **2** |
| turkmenistan-south-2018-10-02 | **2** |
| korpezhe-2018-06-19 | 3 |
| hassi-messaoud-2020-01-19 | 3 |
| turkmenistan-caspian-2017-11-26 | 3 |
| the other 8 MBMP events (single tile) | 5 — unaffected |

Consequences for the text above:

- **libya-sirte "refuted" → unsupported.** Its composite was a median over 2 overpasses, so the
  1.72 → 1.76 t/h result says nothing about the breakdown point. Whether a true 5-overpass
  median rescues the persistent emitter is untested.
- **korpezhe 10.95 → 162 t/h is a bug artifact**, and so is the slope 1.105 → 1.962 it
  dominates. The "members share Korpezhe's contamination" explanation is not supported. On
  current code (MC n = 300, seed 0), the duplicated set gives 166 t/h (4083-px mask); the
  de-duplicated set — 5 distinct same-tile overpasses, 05-20 … 07-29 — gives **no plume**,
  still flagged `possible_reference_contamination`. *Amended later the same day:* every
  Korpezhe number here was computed ~20 km west of the real source (§8 correction), so none of
  them says anything about Korpezhe; they stand only as a demonstration of the duplication
  effect on one chip.
- **The table stays as the record of what was measured** (pre-registration discipline), but it
  must not be cited as evidence about the composite method.
- **Unaffected:** the frozen single-reference baselines (v3–v5.1). 14 of 17 events pin their
  reference, and the other 3 are MBSP, so the picker is never consulted. Also unaffected: the
  2-event gate, which re-passes after the fix (Korpezhe 14.0 ± 22.5, Hassi Messaoud 9.06 t/h).
- **Also fixed:** the single auto picker shared the root cause — on a sub-second Δt tie it
  preferred the cross-tile copy. `dedupe_overpasses` now keeps one product per
  (spacecraft, datatake), preferring the target's tile, for both pickers and the ML scan's
  target list.

The opt-in, default-off status of that time was on the safe side, but its evidential basis is gone. A
re-run of the composite A/B on the fixed picker — with hypotheses re-registered before the run —
belongs with the Phase 11 reference-ladder work.

*Update (2026-12-31):* that test was done on UNEP's plumes instead of the calibration events, with the pass mark written
down first, and the composite passed (§8.7). The calibration events in composite mode, for information, are in §8.7 too.

## 8. Reproduction and calibration results

Two live-EE instruments validate the pipeline. They are complementary: the first is a fast
pass/fail gate on two hand-checked events; the second is a multi-event regression that makes
the LUT / masking changes of Phase 3.5 falsifiable.

**Correction (2026-11-14) — Korpezhe was analyzed 20 km from its source, and most calibration
masks are not at theirs.** Read this before any Korpezhe or calibration number below; the
original text is kept as the record of what was measured.

1. **Wrong location.** Varon et al. 2021 place the Korpezhe source at **38.4939 N, 54.1977 E**
   (Sect. 2, Sect. 3.5 and the Fig. 4 caption; tile 40SBH). From Phase 3 (`af1baca`) on, the
   gate and the calibration event used **53.9648 E**: same latitude, ~20 km west, on plume-free
   desert. The gate's Korpezhe "PASS" (§8.1), the per-LUT Korpezhe values in §8.2 and the
   *LUT history note*, and every calibration baseline's Korpezhe row (v3–v5.1) are retrievals of
   surface residuals. Their agreement with 11.2 t/h was coincidence. A diagnostic run on the old
   chip found the "plume" mask 1.4 km from the box centre; within 500 m of the nominal well the
   field was +0.22 σ.
2. **Wrong method.** Varon quantify Korpezhe with **MBSP** ("We therefore use the MBSP retrieval
   to estimate source rates for Korpezhe"); our event was MBMP. The corrected event and gate run
   MBSP at the published source on the 2018-06-19 T40SBH product.
3. **Corrected gate:** Korpezhe **4.40 ± 4.47 t/h vs 11.2 ± 5.2 → ⚠ MARGINAL** (σ bands overlap;
   point estimate below the ±50 % window; flag `unstable_mask`). The mask touches the source
   (12 m). In the overlay a ~2 km streak runs downwind from the source, but at kσ on a σ ≈ 400 ppb
   MBSP field only the 9 px at the source survive, which is why Q is low. Hassi Messaoud is
   unchanged (9.06 t/h, PASS).
4. **Source-distance audit (new instrument).** `analyze` now records `source_distance_m` (source
   → nearest masked pixel) and flags `source_not_in_mask` when a given source's ±60 m window
   holds no kept component (the selection then falls back to the chip's peak blob, which used to
   be silent), and `source_outside_chip`. Applied to the frozen calibration set
   (`calibration_baseline_v5.2.json`, chips 4.0–5.5 km), the quantified masks split three ways:

   | source → mask | events (13 quantified) |
   |---|---|
   | at the source (≤ 30 m) | rub-al-khali 7, korpezhe 12, turkmenistan-south 14, kazakhstan 30 |
   | near (100–400 m) — plausibly the plume (coordinate error, fragmented mask) | amudarya 106, marib 214, neuquen 366 |
   | **elsewhere (0.8–3 km)** — not that source's plume | algeria 837, permian 952, gulf-of-suez 1471, turkmenistan-caspian 1704, libya-sirte 2878, hassi-messaoud 3010 |

   So **6 of 13 calibration Q values are rates of something other than the catalogued plume**.
   That includes libya-sirte, whose 1.7 vs 14.7 t/h has been attributed throughout (§7.1, §8.2)
   to a contaminated reference. Its quantified mask is 2.9 km from the source, so that
   attribution is unsupported.
   That is a plausible, untested explanation of the long-standing null rank skill (§8.2).
   Restricting to masks within 500 m (n = 7) gives slope 0.81, median ratio 0.66, log-scatter
   0.33, Spearman ρ 0.18 (p 0.70). That's a sensitivity check, not a baseline: n is tiny and the
   500 m cut was chosen after seeing the data.
5. **Baseline v5.2** (LUT v5, ALGO 7, append-only beside v5.1): n = 13, slope 1.145, median
   ratio 0.963, log-scatter 0.471, Theil–Sen 0.344, Spearman ρ 0.203 (p 0.51). Against v5.1 only
   two rows differ. Korpezhe is the correction (9.82 → 4.40 t/h). turkmenistan-south flips from
   excluded (out-of-validity fraction 0.23) to quantified (0.13, 16.5 t/h), and running the
   *v5.1 code* (`2a8bcea`) today reproduces the new value. So that change is upstream EE data
   drift since the July freeze, not code.

6. **Baseline v5.3** (LUT v5, ALGO 8, append-only beside v5.2): n = 13, slope 0.765, median ratio
   0.738, log-scatter 0.349, Theil–Sen 0.161, Spearman ρ 0.049 (p 0.87). **One rate moves:**
   gulf-of-suez, 53.8 → 12.4 t/h (published 20.0). ALGO 7 measured a blob 1.5 km from the source;
   the mask is now linked to it, 238 m away. That single wrong rate was holding the slope above 1:
   without this event both v5.2 and v5.3 give 0.80. So the low bias was already there, and it
   matches the sensitivity check in item 4 (0.81). marib keeps its rate and is now marked as linked. Still elsewhere: 5 of 13
   (algeria, permian, turkmenistan-caspian, libya-sirte, hassi-messaoud).

7. **Baseline v5.4** (LUT v5, ALGO 9, append-only beside v5.3): n = 10, slope 0.947, median ratio
   0.817, log-scatter 0.285, Theil–Sen 0.703, Spearman ρ 0.358 (p 0.31). Two things changed, both
   decided from the images and before any aggregate was computed:
   - **Three references replaced.** Each new one is the reference UNEP used for the same scene.

     | Event | Old reference | Ours before → now (published), t/h |
     |---|---|---|
     | hassi-messaoud | 2020-01-09, clouded over the chip | 8.9, 3.0 km off → 6.3 at the source (7.0) |
     | libya-sirte | tile T34RET, covers 13 % of the chip and not the source | 1.7, 2.9 km off → 17.3 at the source (14.7) |
     | turkmenistan-south | tile T39SYB, covers 59 % of the chip | 16.5 → 26.9 (25.1) |

     The long-standing explanation of libya-sirte, a reference that is itself emitting, was wrong.
     Hassi and Libya touch the source only through a link (§3; 105 and 107 m away), but 97 % and 82 % of
     their masks lie inside UNEP's outline. The new Hassi reference carries
     `possible_reference_contamination`, so its 6.3 t/h may be too low.
   - **Only a mask on the published plume counts.** It must overlap the outline UNEP publishes for the
     scene, by any amount, or be at the source where there is no outline (Korpezhe). Otherwise the
     event is `not_detected` and its rate is kept apart. That removes algeria, permian and
     turkmenistan-caspian, whose rates come from other objects (two of them close to the published
     value by chance). neuquen and amudarya stay: their masks miss the ±60 m source window but lie
     inside the outline. "Any amount" is not a tuned choice: the three removed masks overlap by exactly 0,
     the kept ones have at least 49 % of their pixels inside.

   Do not read 0.947 as accuracy. Ten events is the minimum the harness accepts, the rank correlation
   is not significant, single events are off by up to a factor of three (marib 0.34, kazakhstan 2.8),
   and marib and rub-al-khali are doubtful detections (§8.10 has 75 events instead of ten). The overlap rule is also at its limit: rub-al-khali has 49 %
   of its mask inside the outline. Asking for half would drop it and leave nine events, below the minimum.

### 8.1 Two-event exit gate (Phase 3)

`OPENEARTH_EE_TESTS=1 uv run python scripts/validate_events.py` reproduces two documented
super-emitter events against live Earth Engine (values verified against Varon et al. 2021),
using the v3 (layered) LUT:

| Event | Method | Published | Ours | Verdict |
|---|---|---|---|---|
| Korpezhe, Turkmenistan, 2018-06-19 | MBMP (ref 2018-06-24) | 11.2 ± 5.2 t/h | 13.7 ± 22.7 t/h | ✅ within ±50 %, σ overlaps (wide MC band — see note) |
| Hassi Messaoud blowout (Nov 2019 – Jan 2020) | MBSP, mean of 3 scenes | mean 9.3 ± 5.5 t/h | 8.5 t/h (6.8, 13.2, 5.4) | ✅ within ±50 % |

*Superseded for Korpezhe (2026-11-14): this row was retrieved ~20 km from the source — see the
correction at the top of §8; the corrected gate is MBSP at the source, ⚠ MARGINAL.*

Korpezhe's reference is pinned (its auto pick is the unusable same overpass); Hassi Messaoud is
a continuous blowout, so single-scene MBSP at the well is averaged over three cloud-free scenes.

### 8.2 Multi-event calibration regression (Phase 3.5)

*The newest calibration is in §8.10: 140 events in the Lab's settings. This section describes the 17 events of Phase 3.5,
which `--config pinned` still runs (compare with `--compare 5.4`). Its tables are of older versions and stay as history.*

`uv run python scripts/calibration_harness.py --config pinned` (Earth Engine login) runs `analyze` over the
17 same-scene Sentinel-2 events in `scripts/data/calibration_events.json` — IMEO's
per-scene MARS-S2L quantifications plus the Korpezhe (Varon et al. 2021) anchor, spanning
13 regions and ~5–25 t/h — and regresses our retrieved rate against the published rate.
Every event's published value derives from the *same* S2 acquisition we analyze (the
same-scene principle); the SRON TROPOMI weekly list is excluded (7 km pixels, tens-of-t/h
scale, different overpass — that measures source variability, not our calibration).

**MBSP applicability (a genuine finding, not a nuisance).** *Method is our per-event analysis
choice, not a property of the published event.* Single-scene **MBSP** has no reference to
cancel static surface structure, so over heterogeneous terrain a coherent dark/bright region
inverts to the **clamped LUT ΔΩ grid edge** and the connected-component step engulfs it into a
multi-thousand-pixel false plume of hundreds of t/h (turkmenistan-caspian: 473 t/h, a
9 561-pixel mask that is 76 % LUT-saturated). This is exactly why Varon et al. 2021 prefer
MBMP: **MBSP is reliable only over spectrally homogeneous (arid) surfaces** (Hassi Messaoud).
We therefore **default every event to MBMP with a pinned, plume-free reference** — the
reference pass carries the same static surface structure, so co-located saturation cancels in
the ΔΩ difference (turkmenistan-caspian → 11.9 t/h vs 12.3 published) — and fall back to MBSP
only where no clean reference exists and the retrieval is itself valid. A retrieval whose plume
mask exceeds 20 % LUT-saturated fraction is a **documented exclusion** (`excluded_lut_saturated`,
with the fraction recorded), published-value-blind — never a silent drop and never a crash;
`no_plume` is likewise recorded. `scripts/curate_calibration_events.py --recurate` resolves the
per-event method + reference live.

Baseline (LUT v3, MC seed 0, n = 500; committed at `scripts/data/calibration_baseline_v3.json`):

| Event | Method | Published (t/h) | Ours (t/h) | Note |
|---|---|---|---|---|
| hassi-messaoud-2020-01-19 | MBMP | 7.0 | 7.5 ± 3.7 | |
| algeria-ghardaia-2020-08-27 | MBMP | 6.5 | 5.4 ± 2.0 | |
| neuquen-2022-06-11 | MBMP | 14.9 | 11.8 ± 3.4 | |
| libya-sirte-2020-01-21 | MBMP | 14.7 | 1.7 ± 0.8 | reference itself emitting: noise-chip run independently retrieved ~22 t/h on the "plume-free" ref (recurrent) — MBMP over-subtracts |
| campeche-2024-09-13 | MBSP | 25.4 | — | *excluded:* LUT-saturated (offshore water) |
| ahvaz-2023-12-08 | MBSP | 7.5 | 10.9 ± 10.0 | homogeneous surface; no clean reference |
| gulf-of-thailand-2023-10-05 | MBMP | 15.3 | 17.1 ± 6.2 | |
| turkmenistan-caspian-2017-11-26 | MBMP | 12.3 | 11.9 ± 7.1 | 473 t/h under MBSP (76 % saturated) |
| permian-2023-09-27 | MBMP | 6.9 | 13.2 ± 4.5 | cross-tile reference (per-band ½-px shift, §1) — ~2× over-estimate |
| maturin-2024-02-20 | MBSP | 25.0 | — | *excluded:* no plume above threshold |
| marib-2024-11-02 | MBMP | 7.1 | 2.3 ± 1.3 | |
| gulf-of-suez-2023-09-20 | MBMP | 20.0 | 51.0 ± 17.8 | |
| rub-al-khali-2023-12-09 | MBMP | 5.2 | 12.7 ± 4.3 | 3 343-px MBSP blowup fixed by MBMP |
| kazakhstan-almaty-2019-09-18 | MBMP | 9.6 | 23.8 ± 7.5 | |
| amudarya-2024-05-29 | MBMP | 11.3 | 5.7 ± 1.7 | |
| turkmenistan-south-2018-10-02 | MBMP | 25.1 | 8.3 ± 4.4 | |
| korpezhe-2018-06-19 | MBMP | 11.2 | 5.6 ± 5.0 | pinned plume-free reference |

**Aggregates (15 quantified, LUT v3):** through-origin slope **β = 1.03**, median ratio
**0.97**, robust log-scatter **s = 0.42** (≈ a factor of 2.6). With N ≈ 15 these are
engineering diagnostics, not hypothesis tests. The central calibration is essentially
unbiased; the wide scatter is honest and has known causes we do **not** chase per-event:
(i) *reference quality* — recurrent emitters may have no in-period plume-free reference, so a
contaminated reference over-subtracts (libya-sirte 1.7 vs 14.7; since found to be a wrong tile, §8 item 7); (ii) IMEO/Varon rates embed
*their* wind source while ours is ERA5; (iii) single-scene surface heterogeneity. This baseline
is the reference against which Stage 2 (frozen-mask-LUT footprints) and Stage 3 (LUT v4) are measured;
the harness `--compare` reruns and diffs a fresh run without overwriting it.

**v4 vs v3 — an explicit exit-gate deviation (documented honestly).** The Stage 3 exit gate as
written required `|slope − 1|` to shrink. It **did not**: swapping v3→v4 (masks held fixed by the
frozen mask LUT, so this isolates the column change) moves the four aggregates by ≤ 0.015 each —
*smaller than a rounding wobble against the s ≈ 0.41 scatter* — but in **opposite directions**:

| Aggregate | v3 | v4 | |
|---|---|---|---|
| through-origin slope | 1.027 | 1.042 | away from 1 |
| Theil–Sen slope | 0.200 | 0.190 | away from 1 |
| median ratio | 0.967 | 0.972 | toward 1 |
| log-scatter | 0.424 | 0.413 | tighter |

Both slope-like estimators drift *away* from 1 while both robust estimators improve. This split
is **structurally forced, not evidence against v4**: the residual distribution straddles 1 (median
0.97 < 1 < leverage-weighted slope 1.04), so v4's uniform ~1.6 % lift of every retrieved Q *cannot*
help both sides at once — it pulls the (below-1) median up toward 1 and pushes the (above-1) slope
further past it. We therefore ship v4 as **empirically indistinguishable from v3** on this set, for
physical completeness and the repo-checkable refuted-hypothesis result (§2) — **not** as a
calibration improvement. Both baselines stay committed (`calibration_baseline_v3.json`,
`calibration_baseline_v4.json`) so the comparison is checkable from the repo alone.

**Open finding — a rate-dependent skew.** That the median sits below 1 while the slope sits above
it means we tend to *over*-estimate the largest emitters and *under*-estimate typical ones (e.g.
gulf-of-suez 51 vs 20, kazakhstan 24 vs 10; against marib 2.3 vs 7.1, amudarya 5.7 vs 11.3). This
is a genuine open question, not tuned away: candidate mechanisms are mask-size saturation at high
IME (the k·σ footprint grows super-linearly for a bright plume), U_eff wind-error scaling, and the
IME's heavy upper tail. Left for a future phase.

**Per-event skill is negligible — the aggregate hides it.** Unbiased-in-aggregate says nothing
about whether we can *order* two sources. The rank correlation between published and retrieved
rate is **Spearman ρ = 0.19 (p = 0.5, n = 15)** on v4 — indistinguishable from zero. So the
honest three-part statement is: the central calibration is essentially unbiased **in
aggregate**; individual rates are **order-of-magnitude estimates**; and **ranking two sources
by our Q is unsupported**. The UI and any downstream use must treat a single retrieved rate
accordingly. *(2027-01-01: with 75 events in the Lab's settings ρ is 0.55, §8.10. Our rates do follow UNEP's order, loosely,
and part of that may come from the image both are read from.)*

**LUT v5 and the validity-bound exclusion rename (Phase 7).** Phase 7 ships LUT v5: the ΔΩ grid
extends −0.5 → 6.0 (was → 3.0) so MBSP surface blowups over heterogeneous terrain invert to
large **finite** columns instead of clamping at the grid edge. The shared subgrid is
**bit-identical** to v4 where the two overlap (`test_v5_shared_subgrid_identical_to_v4`), so the
column *mapping* is unchanged — but the extension is not cosmetic for retrieval, because a mask
that previously had pixels pinned at the 3.0 edge now integrates their true larger columns.
Because the old "fraction at the clamped grid edge" test can no longer see out-of-validity
pixels (they are finite now), the documented exclusion is **renamed** `excluded_lut_saturated`
→ **`excluded_inversion_validity`**: the fraction of the mask with |ΔΩ| ≥ 3.0 mol/m² (the MBSP
linearity bound, pinned at the old v4 edge so campeche/caspian-class exclusions stay stable). The
new bound additionally catches two events the edge-test let through — **ahvaz** and
**gulf-of-thailand** (offshore/heterogeneous MBSP, out-of-validity fraction 0.56 / 0.67) — so v5
quantifies **13** events against v4's 15.

The v4 → v5 aggregate movement therefore mixes **two** effects — the un-clamping of retained
events *and* the cleaner exclusion set:

| Aggregate | v4 (n = 15) | v5 (n = 13) | |
|---|---|---|---|
| through-origin slope | 1.042 | 1.105 | away from 1 |
| Theil–Sen slope | 0.190 | 0.124 | away from 1 |
| median ratio | 0.972 | 0.996 | toward 1 |
| log-scatter | 0.413 | 0.441 | slightly wider |
| Spearman ρ | 0.19 (p 0.5) | 0.088 (p 0.78) | rank skill ≈ 0, n.s. |

Un-clamping moves individual retrievals materially — **korpezhe 5.7 → 11.0 t/h, landing on its
11.2 t/h Varon anchor** (its v4 mask was edge-pinned and under-integrated), caspian +18 %, hassi
+14 % — a genuine per-event correction for surface-affected masks. But in aggregate the estimators
again split (median toward 1, both slopes away, as in v3 → v4) and every number moves less than the
s ≈ 0.44 scatter. **v5 is adopted for the correct finite-column physics and the tightened validity
exclusion, not as a demonstrated aggregate calibration gain.** Both baselines stay committed
(`calibration_baseline_v4.json`, `calibration_baseline_v5.json`) so the comparison is repo-checkable.

### LUT history note

*(2026-11-14: these Korpezhe values are from a chip ~20 km west of the source — they illustrate
the LUT-shape sensitivity of ΔΩ-space masking on a surface-residual field, not Korpezhe's
plume. See the correction at the top of §8.)*

**LUT history at Korpezhe (v1 → v2 → v3).** Korpezhe's point estimate moved
9.6 → 5.4 → 13.7 t/h across the three LUTs while the retrieved ΔR field never changed —
*because v1–v3 thresholded the mask in ΔΩ space*, it was invariant under *linear* rescaling of
the inversion but shifted whenever the curve changed shape (v2's single-effective-layer curve
was nonlinearly shallower, collapsing the mask 50 → 12 px). **Phase 3.5 Stage 2 removed this
sensitivity**: the mask is thresholded on the ΔΩ of a *frozen* canonical inversion decoupled from
the reporting LUT (§3), so a reporting-LUT swap changes only the columns and IME, never the
footprint (`test_footprint_invariant_under_lut_swap`).

Masking on the LUT-*independent* raw `−ΔR` field was tried first (the obvious way to get
invariance) and **rejected after diagnosis**: for the MBMP-heavy calibration set it gave masks
with *zero* overlap with the true plume. Two causes — (i) the raw ΔR difference does not cancel
co-clamped surface structure the way the per-pass ΔΩ difference does, so its tail is dominated by
surface edges; (ii) the mask component displaces off the seeded source (the offsets are not
systematically downwind, so not simple advection). The per-pass inversion is what localises the
plume, so the frozen-mask-LUT keeps it while still decoupling the footprint from calibration. The
remaining Korpezhe MC width is genuine plume-footprint ambiguity for this intermittent,
different-date-reference event — we report the wide band rather than tuning k to shrink it.

### 8.3 Synthetic-truth benchmark (S2CH4, Phase 9)

The calibration harness (§8.2) measures us against *published* rates — a handful of events, each
with its own reference-selection and wind error folded in. The **S2CH4 benchmark** is the
complementary instrument: it measures retrieval + inversion + mask + IME fidelity against
*per-pixel ground truth*, with those confounders removed. The dataset (Gorroño et al. 2023, *AMT*
16:89; Harvard Dataverse doi:10.7910/DVN/KRNPEH v2, **CC0**) forward-models WRF-LES methane plumes
of **known flux** onto three real Sentinel-2A L1C base scenes (Hassi Messaoud, Permian, Korpeje) —
5 plume shapes × ~90 flux levels (Q0 = plume-free) per site, 1345 files. `scripts/s2ch4_benchmark.py`
recomposes `detect.py`'s **pure** chain (MBSP + MBMP → reporting-LUT + frozen-mask-LUT inversion →
`detect_plume` → `emission_over_mask`) on the file-fed arrays; it never calls `analyze` (which is
EE-bound) but imports the same functions and constants, so the two invert identically. Fixtures for
three Hassi files are committed; the full ~925 MB download and every `--freeze` are manual (like the
calibration harness). Offline tests run on the fixtures only.

**Declared conventions** (stamped in the frozen JSON): the MBMP reference is the **same-scene Q0**,
a *perfect-reference upper bound* — the benchmark does **not** measure reference-selection error
(that is Phase-10 material, on live pairs). Truth mask = pixels ≥ 5 % of the product's peak truth
ΔXCH4 (Q-invariant, since the forward model is linear in flux). IME uses the file's **true U10 with
σ_u10 = 0**, isolating retrieval/mask/IME error from wind error. Two source modes are recorded:
*hinted* (source_rc at the truth peak — the site-monitoring case) and *blind* (screening). Minimum
detectable Q := the lowest Q bin with ≥ 50 % detection across the 5 plume shapes.

**v1 (ALGO 6) baseline.** Per-site minimum detectable Q is **~0.5 t/h** at the homogeneous arid
sites (Hassi, Korpeje) and **~5 t/h** at heterogeneous Permian — the same order as Gorroño's
published 1–2 / 5–10 t/h (a sanity band, not a gate; ours is optimistic *by construction* — a
perfect same-scene reference and zero wind error). The retrieval **tracks truth almost perfectly in
rank** (Spearman ρ = 0.98, MBMP hinted, Hassi) with a **tight scatter** (log-scatter 0.05) around a
**~38 % low bias** (slope-through-origin 0.62; in-truth-mask ΔXCH4 bias −97 ppb, RMS 131 ppb). This
is the honest upper-bound picture: the pipeline is precise and monotonic; the residual is a
systematic column low-bias consistent with the ~25 % Varon-anchor offset (§7). **MC ±1σ coverage of
truth is 0 % for MBMP** — the systematic bias exceeds the σ budget, so the Monte-Carlo band (which
propagates masking/retrieval/model noise, not the LUT bias) does not reach truth. A first-class
honesty finding: our reported σ is *not* a bias bar.

**v2 (ALGO 7 bundle) vs v1 — approximately neutral, as predicted.** The A/B (`s2ch4_benchmark_v2.json`
vs `…_v1.json`) is the bundle's regression guard, not a win: MBSP slopes and CI coverage improve
slightly (CI 0.16→0.20); MBMP central bias is stable (slope 0.622→0.625); Permian MBMP log-scatter
**halves** (0.158→0.081) — the robust cut trades a hair of slope for precision. No systematic
degradation, so the bundle merges. **NHI fires on 4 pixels** (predicted 0): the un-guarded sign
rules fired on 13, all at the *single* deepest-absorption pixel of plume shape 4 at extreme flux
(46–50 t/h), where the WRF-LES forward model drives B11 reflectance negative/near-zero and the
ratio condition flips. The physical ρ ≥ 0 validity guard (surfaced in review, adopted pre-merge —
reflectance is non-negative, so negative artifacts are invalid data, never flares) removes the
negative-B11 cases; the residual 4 are the same extreme-flux pixel with near-zero-but-positive
B11 — a **simulation boundary artifact, not a realistic false positive** (~3 × 10⁻⁷ of pixels),
reported honestly rather than guarded away.

**α,β (F6) evidence block.** For every detected MBMP-hinted product we back out the implied effective
wind U_eff = Q_true · L / (IME · 3600) and fit U_eff = α·U10 + β against the file's true U10. The
pre-declared decision box adopts a refit **only if** the U10 span ≥ 3 m s⁻¹ **and** the fit CI
excludes the Varon constants. Outcome: the three sites (× plume shapes) span only **1.12 m s⁻¹**
(U10 ∈ {2.69, 3.03, 3.75, 3.77, 3.81}) — **insufficient wind diversity**, so the block ships as
recorded evidence with **no refit** (the fitted slope is a nonsense −0.11, an artifact of a weak
trend through clustered winds; the span gate is exactly why we do not adopt it). This closes the
audit's F6 question honestly — *measured*, not deadlocked — and the answer is "not enough wind
range in this dataset to recalibrate α,β."

**v3 (ALGO 8) vs v2: no regression.** The benchmark always finds a solid component at the source under
MBMP, so the link has nothing to add: every MBMP and blind number is identical. Under hinted MBSP the
slope, rank and coverage move by ≤ 0.05 (`s2ch4_benchmark_v3.json`).

### 8.4 Published-plume test set

`scripts/data/published_plumes_v1.json` holds 17 Sentinel-2 scenes at six sites whose emission truth
comes from published studies, with every pipeline run made on them (38 runs, ALGO 7, LUT v5, run
2026-11-14 to 2026-11-23). It asks a different question from §8.2: with the source location given,
does the mask land on the source, and does it stay off the source when nothing is emitted? It was
assembled after ALGO 7 was fixed and nothing was tuned on it. Two of the six sites (Korpezhe and the
Varon et al. 2021 well pad at Hassi Messaoud) are also emitters in the calibration set, on other
dates.

Rates in t/h. *At source* means a mask exists and `source_not_in_mask` is not flagged. *Auto* and
*pinned* say who chose the MBMP reference.

| Scene | Published | MBMP | MBSP |
|---|---|---|---|
| Karaturun 2023-06-09 | 63.3 ± 42.0 | auto **54.5 ± 20.2**; pinned **107.5 ± 39.9** | **116.8 ± 43.6** |
| Hassi Messaoud blowout 2020-01-04 | 21 ± 6 | auto **32.7 ± 11.2** | 4.0 km off |
| Korpezhe 2018-06-29 | 56 ± 24 | auto **38.2 ± 15.0** | **62.5 ± 24.9** |
| Russia pipeline 2021-06-18 | 269 ± 67 | auto **125.7 ± 69.4**; pinned **171.2 ± 78.0** | **163.1 ± 111.3** |
| Hassi Messaoud blowout 2020-01-07 | leaking, no rate | auto **76.6 ± 38.5** | **94.2 ± 47.9** |
| Karaturun 2023-06-19 | leaking, no rate | auto misses (173 m off); pinned **745 ± 498** | no plume |
| Karaturun 2023-07-14 | leaking, no rate | pinned **363 ± 99** | **387 ± 106** |
| Hassi Messaoud 2019-11-20 | 8.5 ± 5.7 | auto **2.8 ± 1.7** (15 px); pinned 4.5 km off | **6.2 ± 4.9** (9 px) |
| Ehrenberg 2021-10-19 | 7.2 metered | pinned **10.8 ± 4.6** | 6.3 km off |
| Ehrenberg 10-22, 10-27, 10-29, 11-03 | 1.69, 3.5, 5.18, 1.4 metered | pinned, all 3.7–5.9 km off | all 6.3–6.6 km off |
| Controls (4 scenes) | no emission | none at source; 3 of 4 report a rate elsewhere | none at source; 4 of 4 report a rate elsewhere |

**Bold** = at the source. What the set supports:

- **Published rate of 20 t/h or more: 4 of 4 at the source** with MBMP and the automatic reference,
  at 0.47 to 1.55 times the published rate. MBSP finds 3 of 4.
- **Leaking, but no published rate for the date: 3 of 3 at the source with at least one MBMP run.**
  2023-06-19 needs the hand-picked pre-accident reference, and 2023-07-14 was only run with it. The
  studies give no rate for these overpasses, so they must not be counted as known large plumes.
- **Below 10 t/h: 2 of 6 at the source** in at least one MBMP run. One of the two is a 15 px
  `unstable_mask` that disappears with the study's own reference day.
- **A rate is not a detection.** When no mask touches the source, the pipeline still reports the
  strongest blob in the chip, up to 173 t/h with MBMP on a control. Read `source_not_in_mask` first.
- **The two later Karaturun rates are not credible.** They are 7 to 37 times the 20–50 t/h the study
  calls typical. On 2023-07-14 MBSP, which uses no reference, gives the same answer as MBMP, so the
  signal is in the target scene. Burnt or soot-covered ground is the likely cause; it is not proven.
  ALGO 7 did not mark it; ALGO 8 flags every MBMP run of these scenes `surface_change` (§7).

**Re-run under ALGO 8 (2026-12-30).** The table above stays as the ALGO 7 record. This set was used to
develop the source link and to choose the `surface_change` cut, so for ALGO 8 it is no longer an
independent test. What changed:

| Scene | ALGO 7 | ALGO 8 |
|---|---|---|
| Hassi Messaoud 2019-11-20, pinned 2019-10-06 (published 8.5 ± 5.7) | 4.6, 4.5 km off | **4.1 ± 2.7**, linked |
| Ehrenberg 2021-10-29, pinned (metered 5.18) | 23.0, 5.9 km off | **4.9 ± 2.7**, linked |
| Hassi Messaoud 2019-11-20, auto / MBSP | **2.8 ± 1.7** / **6.2 ± 4.9** | **2.4 ± 1.3** / **5.2 ± 3.5** |

Below 10 t/h that is 3 of 6 scenes at the source instead of 2, and the 2019-11-20 plume no longer
disappears with the study's own reference day. All controls still have nothing at the source. The
off-source runs keep their ALGO 7 rates, except the two that are now linked.

Limits: 17 scenes, chosen by hand; satellite-derived truth everywhere except Ehrenberg; and the source
location was supplied, so this says nothing about blind search. The journal version of the Karaturun
study and the Ehrenberg supplement could not be opened when the values were checked. The JSON records
which version each value was checked against.

### 8.5 A plume-shape test at a known source (2026-12-31, tried as a hint and removed)

**Status.** The Lab shows no verdict of this test. As the hint `possible_plume` it was in the app for a day (ALGO 11 and
12) and was taken out again (ALGO 13): it missed most plumes and, at the default area, came up almost as often without
one. The numbers are below. It was tested again on new scenes with the composite reference and failed one of four pass marks
(§8.9), so it stays out. The score is still stored with each run (`shape_score`), and the rate from which simulated plumes would pass is
still shown.

**Why.** Of UNEP's plumes at ≥ 5 t/h the current rule (a solid piece of mask within ±60 m of the source)
finds about a third. UNEP's own reference scenes barely change that (22 instead of 19 of 56). Yet for
73 % of the missed ones the published outline stands out in our ΔΩ field against 95 % of same-shape
places in the scene. That is an upper bound, since the outline was drawn on the same scene.

**What was tried.** 32 plume templates starting at the source (16 directions, two lengths, background from
the flanks), restricted to ±68° of the ERA5 wind and scored against the same template all over the scene.
The footprint is then the smoothed field above 2.5 σ inside the downwind cone. Everything was set on 156
plumes and 156 plume-free dates. The pass marks were written down before one look at 93 further
plumes (≥ 5 t/h) and 93 plume-free dates at 40 other sources.

| | Set it was built on | Fresh sources |
|---|---|---|
| Strong plumes found, current rule → shape test | 39 % → 63 % | 35 % → 55 % (+19 points, 95 % interval +7 to +32) |
| Footprint at least half inside the outline | 33 % → 53 % | 29 % → 42 % |
| False hits on plume-free dates | 10 % → 10 % | 8 % → 17 % (allowed: +5 points) |
| Rate / published, median; log-scatter | 0.73; 0.18 → 0.85; 0.16 | 0.65; 0.27 → 0.82; 0.33 |

**Verdict: not adopted for masks or rates.** It does find more, but on fresh sources the false hits rose from 7 to 16 of 93
dates, about twice what the pass mark allowed, and the rates scatter no less. Whether it is really worse
there than on the set it was built on is open (10 % against 17 % could be chance, p ≈ 0.12). A cut chosen to repair
that on the same scenes would need another fresh set. "Plume-free" is UNEP's reading, so some of the
false hits may be faint plumes; not checked.
Inverting the pass ratio instead of each pass did not help either (footprint inside the outline
42 % → 38 %, interval −12 to +3) and brought back rates several times too high on bright ground.

**What shipped instead (ALGO 11 and 12, `shape.py`): a hint with a stricter cut.** At equal false hits the shape test is the
better one: on all scenes opened by then, about 46 % of the strong plumes at 6 % false hits, where the mask rule finds
21 to 27 % at any threshold and window. So the cut went from 4.19 to 5.0. That choice had the scenes of the table
above in view. The pass mark for the check, written down first: the test must find more strong plumes than the mask
rule, and at most 15 % of the plume-free dates may be false hits.

*Correction (2026-12-31).* This section first called the 128 scenes of that check "never opened before". That was
wrong: 19 of them (8 strong plumes, 11 plume-free dates) were also among the 186 scenes above. Without them the test
finds 12 of 27 strong plumes (mask rule 9) and has 3 false hits on 53 plume-free dates (mask rule 2), so the pass
mark still holds. One more plume-free date shows an opened image from a point 0.5 km away; it is still counted. The 243
unseen scenes of §8.6 give a larger check of the unchanged hint, with one reference:

| Score ≥ 5.0 | Mask rule | Shape test | Hint: shape test only |
|---|---|---|---|
| Strong plumes, first check, clean part | 9 of 27 | 12 of 27 | 6 |
| Plume-free dates, first check, clean part | 2 of 53 | 3 of 53 | 3 |
| Strong plumes, §8.6 scenes, 5 km area | 52 of 118 | 55 of 118 | 15 |
| Plume-free dates, §8.6 scenes, 5 km area | 11 of 125 | 9 of 125 | 5 |
| Strong plumes, §8.6 scenes, 10 km area | 54 of 118 | 58 of 118 | 15 |
| Plume-free dates, §8.6 scenes, 10 km area | 16 of 125 | 19 of 125 | 13 |

On a 5 km area the hint comes up on 13 % of the strong plumes (95 % interval 7 to 20 %) and on 4 % of the plume-free
dates (1 to 9 %), Fisher p = 0.018. That rests on half of the sources: at 21 sources near calibration or hand-checked
ones it is 9 of 65 against 0 of 72, at the 33 sources of earlier UNEP sets 6 of 53 against 5 of 53. The split was looked
at afterwards, but it means the 5 km result is not secure. **On the Lab's default 10 km area the hint does not separate
them:** 13 % against 10 % (6 to 17 %), p = 0.69. On the same plume-free dates the larger area adds eight hints and
removes none (p = 0.008). A likely reason is that the score itself rises on the larger area (by 0.3 in the median on 56
earlier scenes) while the cut stays; not checked further. These p-values treat scenes as independent, though many share
a source. The shape test alone is still no measurable gain over the mask rule: 15 plumes gained and 12 lost at 5 km
(p = 0.70), 15 and 11 at 10 km (p = 0.56). That is too little for a hint in the app, so it was removed.
Counted only over the scenes where it could appear at all, those with nothing at the source by the mask rule, the 10 km
figures are 15 of 64 against 13 of 109 (23 % and 12 %, p = 0.056; looked at afterwards). A new test may
still find something in it, but about half of the hints on these scenes were wrong.

`possible_plume` was set only where the mask rule had nothing at the source. It carried no mask and no rate, and needed
a source and a reference pass. An earlier comparison of the two area sizes on 28 strong plumes and 28 plume-free dates
showed no more false hits at 10 km (4 on both). It was too small to see what the table shows.

The counts of the first check are from a rerun after blind pixels and pixels without data were left out of the test (see below), with
nothing tuned. Of 626 runs (19 scenes counted twice) it changed the hint in three, none of them in the first check, and no mask.

**What a scene can show at all.** The test's own noise gives a limit for each scene. For 1500 synthetic plumes added to
plume-free fields, half are seen at 3.2 · noise · U10 and nine in ten at 6.4 · noise · U10 (Lab: "Visible from (simulated)").
In UNEP's plume scenes with a limit the medians are 4.4 and 8.7 t/h. That leaves out strong wind and blind ground, and
with them 56 of 149 strong plumes. Of the other 93, the test finds 29 of the 36 above the upper rate of their
scene (81 %), 15 of the 28 between the two rates (54 %) and 9 of the 29 below the lower one (31 %).
This is not an independent check: the 93 come from the scenes used to choose the cut and from the 186 above. The scenes
of §8.6 are a fresher one, and agree: 23 of 28 above, 19 of 33 between, 3 of 27 below (5 km area).
Real plumes do worse than synthetic
ones, which would give 66 % found overall against 57 %. The synthetic plumes had winds of 2.7 to 3.8 m/s. For real
ones the scaling holds up to 6 m/s (33 of 43 above the upper rate found, all rates) and fails beyond (1 of 6),
so no limit is given there. None is given either where the
source is on blind ground (§7). Blind pixels and pixels without data are left out of the comparison: they are exactly
0 and would pass for very quiet ground. With less than half of the area seen, or of the 300 m around the source,
the test gives no answer. Without blind pixels the two factors would be 3.1 and 6.0; they were left as they are,
which is slightly cautious.

Of the 40 strong plumes missed in scenes with a limit, 33 are below its upper rate: most of what is still missed there
is close to or below what the difference of two scenes can show. A quieter background from more reference scenes was the
obvious next step. It was tried (§8.6) and is not enough.

### 8.6 Several reference days per scene (2026-12-31, not adopted)

**Question.** Does combining several reference days find more plumes at a known source than one reference, without more
false hits?

**Method.** Up to five references with the target's orbit and spacecraft, nearest first, each passing the pixel check of
§7. One ΔΩ field per reference with its own air mass factor; blind and missing pixels are left out; then the pixel
median. It is used only where its background is quieter than the single reference's (four scenes in five). All
thresholds are the shipped ones. Truth is UNEP's table, strong plumes at ≥ 5 t/h.

**The background does get quieter.** The shape test's noise falls to 0.75 of the single reference's (median of 60
plume-free scenes opened before; 0.8 is expected for five equally noisy days). It gets worse where the single reference is only days away and the ground
or the sun angle changes over the season.

**No gain in plumes found.** The scenes and the pass mark were fixed before opening them: more strong plumes hit
by the mask, with the 95 % interval (bootstrap over 0.5° cells) above zero, on the 5 km area, and more of them at 10 km
as well; false hits of the mask and of the shape test at most 4 points higher; the rates' log-scatter at most 0.05 higher.

*Ten of the 253 final scenes were not new* (8 strong plumes, 2 plume-free dates). They had been compared with the earlier
UNEP sets only; calibration events, hand-checked and published scenes were forgotten. This was found in review, by image
and position against every list, the noise-floor pairs included. The table leaves them out. The images are new, the
places are not: all 54 sources lie near ones used before.

| Mask at the source | Single | Several | Difference |
|---|---|---|---|
| Strong plumes, scenes opened before (5 km) | 64 of 176 | 84 of 176 | +11 points (+6 to +17) |
| Plume-free dates, scenes opened before (5 km) | 25 of 302 | 24 of 302 | 0 (−3 to +3) |
| **Strong plumes, final check (5 km)** | **52 of 118** | **52 of 118** | **0 (−8 to +9)** |
| Plume-free dates, final check (5 km) | 11 of 125 | 12 of 125 | +1 (−2 to +5) |
| Strong plumes, final check (10 km) | 54 of 118 | 55 of 118 | +1 (−7 to +9) |
| Plume-free dates, final check (10 km) | 16 of 125 | 14 of 125 | −2 (−5 to +3) |

With the ten scenes, as the check was first run: 56 and 57 of 126 strong plumes at 5 km (−7 to +9 points), 58 and 60 at 10 km.

**Verdict: not adopted.** The gain on the scenes opened before did not repeat. A true effect anywhere between −8 and
+9 points is not excluded. (The automatic choice has since become the composite of §7.1, another way to combine days, after its
own test, §8.7.)

**Weaker plumes** were only looked at on scenes opened before: of 129 plumes below 5 t/h the mask finds 34 instead of
28 (p = 0.26) and the shape test 54 instead of 39 (p = 0.003). The final check held only plumes at ≥ 5 t/h, so for
weaker ones there is no clean result.

**What limits detection then.** On the final plume scenes the simulated "visible from" rates fall by about a quarter
(median factor per scene 0.73). That brought the mask rule no measurable gain, but does not show that noise is no limit: these rates describe the shape test, not the mask rule. In 53 of the 66 strong plumes the mask
rule still misses with several references, it marks another object in the scene instead. The practical limit is unchanged: with one reference
and a 5 km area, 36 % (64 of 176) and 44 % (52 of 118) of UNEP's plumes at ≥ 5 t/h are found at the source on the two
sets, with 8 to 9 % false hits (13 % on a 10 km area).

**Seen, but not tested.** These were not pass criteria and need a check of their own. On the 37 plumes both ways hit
where several references were used, the rate's log-scatter against UNEP falls from 0.31 to 0.19 (10 km: 0.36 to 0.20),
but on the scenes opened before only from 0.25 to 0.23. The shape test passes 65 instead of 55 of 118 strong plumes, with
9 false hits on both. The repaired composite option (§7.1), run once at 5 km, hits 59 of 118 strong plumes (15 gained, 8
lost against one reference; +6 points, −2 to +15) and 14 of 125 plume-free dates (6 gained, 3 lost). That can be chance,
and it was looked at after the result above, so it is no evidence of a gain. A spare set at 43 other sources was kept
unopened for one such check. By its author's count 3 of its 92 strong plumes are calibration events and must be dropped first.
*Update (same day):* the check was done on a new and larger list (§8.7), which contains 63 scenes of the spare set.

### 8.7 The composite against one reference, on unopened scenes (2026-12-31, adopted)

**Question.** Should the Lab's automatic reference be the repaired composite (§7.1) instead of one scene?

**Method.** Both go through the shipped `analyze()` (code of ALGO 12) with the same scene, box, source position and seed, all thresholds
as shipped. The box is the Lab's own, 10 km (its default) and 5 km around the source. Scenes come from UNEP's table by a fixed seed:

- 428 plumes of ≥ 2 t/h (169 of ≥ 5 t/h) at 99 sources, at most 10 per source;
- 1043 plume-free days, 647 at the same sources and 396 at other places UNEP watches.

A *hit* is a mask that touches the source. Intervals come from a bootstrap over 0.5° cells. Scene list, pass mark, code and report script were
fixed, with checksums, before any scene was opened, and the report was run once, after every scene had finished. No image of these days within
10 km had been used before in any role: test sets, calibration, noise floor, notes, or any earlier download. The scene list and UNEP's
data are not in this repository (CC-BY-NC-SA). SHA-256 of the pass mark:
`bf31f8d3e752d9f0120839bfb050d73de8a0527292c36c34184b8dea7df53af9`, of the scene list:
`284ebd4d99d8eb812ead76a09f8a7c438d9d61db866ad1a9f59ba9442b5e52fe`.

In review every number of the two tables was computed again from the raw results with a separate script, and all 1471 scenes were run again
from the stored images, at both sizes and with both references: no difference. (The fault of the next paragraph was in the stored images, so this could not show it.) Clustering by source or by 1° cells
moves the limits by less than 1.5 points. Every composite had at least three days (1466 of them five).

**Corrected on 2027-01-02: image edges.** The download written for this test stored about -214,748 where a strip ends and the image has no data, which the retrieval took for ground (§8.11). That touched 59 of the 1471 scenes at
10 km, through the image itself or its single reference day; inside a composite such pixels were left out anyway. The 59 were run again the way the app reads them, and all numbers of this section are from after that, unless
they are marked as looked at by eye. No mark and no criterion changed sides. At 10 km eight marks at the source disappear, seven of them false ones, and none is added; at 5 km it is one plume with one reference day. Before the correction the two
main rows read 143 → 192 plumes (+11.4) and 126 → 136 false hits (+1.0).

**Pass mark and result.** All five had to hold.

| | Criterion | Result |
|---|---|---|
| 1 | 10 km: more plumes hit, 95 % interval above 0 | +11.7 points (+8.1 to +15.5) |
| 2 | 10 km: false hits, one-sided 95 % limit below +5 points | +1.1, limit +2.8 |
| 3 | 10 km: gain minus rise in false hits at the same sources ≥ 3 points | +9.7 |
| 4 | 10 km: median rate / UNEP 0.6 to 1.4, robust log-scatter at most 0.10 higher | 0.94; 0.56 instead of 0.73 |
| 5 | 5 km: gain above 0, false hits at most +3 points | +10.0, +1.7 |

| Mask at the source | One reference | Composite | Difference in points (95 %) |
|---|---|---|---|
| **Plumes ≥ 2 t/h, 10 km** | **142 of 428** | **192 of 428** | **+11.7 (+8.1 to +15.5)** |
| … of these ≥ 5 t/h | 83 of 169 | 102 of 169 | +11.2 (+5.3 to +17.9) |
| … of these 2 to 5 t/h | 59 of 259 | 90 of 259 | +12.0 (+8.0 to +16.1) |
| Plume-free, all places, 10 km | 122 of 1043 | 133 of 1043 | +1.1 (−1.1 to +3.2) |
| … of these at the plume sources | 86 of 647 | 99 of 647 | +2.0 (−0.9 to +4.8) |
| … of these at other places | 36 of 396 | 34 of 396 | −0.5 |
| **Plumes ≥ 2 t/h, 5 km** | **148 of 428** | **191 of 428** | **+10.0 (+5.8 to +14.5)** |
| … of these ≥ 5 t/h | 88 of 169 | 100 of 169 | +7.1 (+0.6 to +13.9) |
| Plume-free, all places, 5 km | 106 of 1043 | 124 of 1043 | +1.7 (−0.6 to +4.1) |
| … of these at the plume sources | 74 of 647 | 92 of 647 | +2.8 (−0.6 to +6.1) |
| … of these at other places | 32 of 396 | 32 of 396 | 0 |

**Verdict: adopted.** The composite is the automatic reference from ALGO 15 on. The gain does not hang on one region: it stays between
10.7 and 12.4 points when any single cell is left out. Nor does it hang on masks beside the plume: counting only hits that also touch UNEP's
outline, it is 130 → 181 of 428 at 10 km (+11.9, +8.4 to +15.5) and 138 → 179 at 5 km (+9.6, +4.9 to +14.4).

*Also promised with the pass mark, whatever the outcome.* The plume-shape test (§8.5, score ≥ 5) passes 196 → 219 plumes at 10 km (+5.4, −1.4 to
+11.9) and 178 → 207 at 5 km (+6.8, +1.2 to +12.6), with 107 → 99 and 80 → 82 false hits on plume-free days. The hint that was removed in
ALGO 13 (shape test without a mask at the source) would have come up on 86 → 77 plumes and 67 → 43 plume-free days at 10 km, 73 → 68 and
49 → 39 at 5 km. With the composite at 10 km that is 18 % of the plume days and 4 % of the plume-free ones, a clearer difference than on the
scenes of §8.5. No pass mark for bringing the hint back was set, so this is a reason to test it again and not the test.

**What it does not show.**

- *The images are new, the places are not.* 94 of the 99 plume sources lie within 5 km of a place looked at before, the other five 9 to 21 km away.
- *More than half the plumes are still missed*: at 10 km 45 % are hit instead of 33 %, of those ≥ 5 t/h 60 % instead of 49 %.
- *About one plume-free day in eight gives a false hit at the source*, with either reference. At 5 km the false hits at the plume sources
  went from 74 to 92 of 647. Scene by scene that is more than chance explains (p = 0.03, not corrected for the number of comparisons);
  over cells the interval includes 0. So a small rise there is likely, and it is smaller than the gain.
- *Rates.* On plumes both hit, the median rate / UNEP is 0.94 (10 km) and 0.92 (5 km). Over every composite hit it is 0.86 and 0.83. UNEP's
  rates are estimates from the same kind of image, not ground truth. The smaller scatter is clear at 10 km only (difference −0.33 to −0.01;
  5 km: −0.23 to +0.07).
- *When it is wrong, it is more often very wrong*, see below.
- *A source position was always given.* Runs without one were not tested.
- *Clouded or changed days.* The composite's days are chosen by their metadata. On 24 of the 428 plume days three or more of them fail the pixel
  check of §7; there the composite finds as many plumes as one reference (8 and 8). With two such days it is 20 → 22 of 41, with one 37 → 49 of
  118, with none 77 → 113 of 245. No group does worse, but the last ones are small. (10 km, looked at after the result.)
- *Every scene had enough days for a composite.* UNEP watches places with frequent clear passes. Elsewhere the fallback to one reference
  will be needed more often.
- "Plume-free" means UNEP listed nothing within 10 km that day in a Sentinel-2 image that was at least 90 % clear. Small plumes may be there; that affects
  both alike. On 8 of the 1043 days UNEP does list a plume from Landsat or a cloudier image, which the selection missed (found in
  review). Without them the false hits at 10 km are 121 and 133 of 1035.

**Very large false hits.** This was looked at after the result, so it is a description and no test. On plume-free days, false hits at the source with a
rate above 100 t/h went from 9 to 20 of 1043 (10 km, p = 0.05) and from 5 to 13 (5 km, p = 0.06). UNEP's highest rate in
this list is 77 t/h. On plume days there is no such rise: hits at more than 5 times UNEP's rate went from 10 to 7, and the share within a factor of 2 is
70 % instead of 69 %.

- *Where.* The rise comes from western Turkmenistan: 3 → 14 there, 6 → 6 everywhere else. 13 of the 20 lie at three sources. By 0.5° cell, 7 got
  worse and 4 better, so the p-value by scene overstates it. It is largest at a cut of 100 t/h (50 t/h: 22 → 28, 200 t/h: 5 → 10).
- *What the mask follows*, by eye: ground that is wetter or darker than on the reference days in 15 of the 20, among them a salt basin that floods; vegetation in 3, the sea
  in 1, unclear in 1. The 8 that only the single reference has follow the same kinds of ground.
- *Why.* Probably because the composite's days lie further away (typically 30 days in these cases, the single reference 10) and the ground changes in
  between; not shown. Only a part is days that a single reference would not be allowed to use: 35 % of the days here fail the pixel check of §7, 26 % on other days at the
  same sources, 17 % overall.
- *Warnings.* `reference_mismatch` is set on 3 of the 20. "Looks like ground, not gas" is raised on 15 (§8.8).
- *A remedy, tried on these opened scenes only* (since tested on unopened ones and adopted, §8.9): leave out the days that fail the pixel check and use one reference if fewer than three remain. Large false hits
  20 → 13 (10 km) and 13 → 8 (5 km), all false hits 133 → 129 and 124 → 113, plumes 192 → 194 and 191 → 197. That looks
  good, but it needed its own test. Taking only the three nearest days loses plumes (192 → 176).

*During the run* the downloads stopped twice when the network changed, and were resumed with the same files; extra workers with the same script
were added at 5 km. The frozen files were checked again before the result was read.

**Calibration events (§8 item 7), for information.** The events pin one reference each, so the new default does not touch them:
a run on ALGO 13 gives every rate and σ of baseline v5.4 again. The harness refused to freeze a composite baseline then, because a baseline
should move only when the retrieval changes (since 2027-01-01 the composite has a baseline of its own, v5.5, §8.10). Run once with `--reference-mode composite`, the same 10 events are quantified:

| Aggregate | Pinned reference (v5.4) | Composite |
|---|---|---|
| slope through origin | 0.947 | 0.909 |
| median ratio | 0.817 | 0.734 |
| log-scatter | 0.285 | 0.092 |
| Theil–Sen slope | 0.703 | 0.852 |
| Spearman ρ | 0.358 (p 0.31) | 0.830 (p 0.003) |

The scatter falls mainly through two events that read far too high with one reference: rub-al-khali 12.9 → 4.7 t/h (published 5.2) and
kazakhstan-almaty 26.7 → 7.0 (9.6). The median rate gets lower, which fits the 0.86 above. These are ten events that have been
looked at many times, so this is no independent evidence. Three events stay undetected with either reference (algeria, turkmenistan-caspian, permian).

### 8.8 Which warnings mean something (2026-12-31, ALGO 16)

**Question.** The Lab had grown about 20 flags. 135 of 139 right detections at a source carried at least one, so a
flag said nothing. Which of them tell a right detection from a false one?

**Method.** Every flag on 860 scenes from UNEP's table (5 km area, all opened in earlier tests): 302 plumes of 5 t/h or more,
129 weaker ones and 429 plume-free days. *Right* is a mark on a plume day that touches UNEP's outline, and is at the source where
one is given: 139 with a source, 106 without. *False* is a mark on a plume-free day (at the source: 36), without a source also one off UNEP's
outline (548). Each flag is counted only where it can appear. The comparisons were written down first.

| Flag up to ALGO 13 | False marks flagged | Right marks flagged | Now |
|---|---|---|---|
| `source_not_in_mask` | marks over 1 km off: 0 of 137 touch UNEP's plume | | "Not at your source" |
| `reference_mismatch`, `incomplete_reference` | 15 of 17 bad days, 0 good ones (§7); 3.6 × the noise | | "Comparison image unusable" |
| `blind_ground` | strong plumes found: 10 of 40 with it, 101 of 262 without | | did not repeat on fresh images (below): a note |
| `surface_change`, no source | 253 of 548 | 7 of 106 | "Looks like ground, not gas" |
| `surface_correlated`, no source | 116 of 548 | 3 of 106 | same |
| `lut_hi_clipped_mask`, no source | 85 of 548 | 4 of 106 | same |
| `possible_reference_contamination`, no source | 247 of 548 | 11 of 106 | same |
| `possible_reference_contamination`, at the source | on 24 of 121 days with a plume in the reference | on 86 of 459 without | gone |
| `flare_lit_*` | strong plumes found: 20 of 49 with a flare on the target day, 91 of 253 without | | failed on fresh images (below): a note with the distance |
| `below_noise_floor` | 28 of 36 | 116 of 139 | gone |
| `unstable_mask` | 19 of 36 | 46 of 139; 43 of those 46 rates are within 3 × UNEP's | gone |
| `source_linked_mask` | 13 of 36 | 43 of 139 | gone |
| `not_b12_dimming` | 2 of 36 | 10 of 139 | gone |
| `cloudy_chip` | 235 of 253 flagged images are clear (bright desert) | | gone |
| `different_orbit_reference`, `cross_tile_reference` | noise × 1.02 (163 pairs) and × 1.06 (8 pairs) | | a line in the details |
| `nan_in_mask` | cannot fire: NaN never passes the threshold | | gone |
| `net_negative_ime` (ML) | 5 of 89 off UNEP's outline (3 of 45 on plume-free days) | 0 of 57 | "ML footprint is negative" |
| ML "physics agrees" | 77 of 89 | 51 of 57 | compares the places: 10 of 89 against 22 of 57 |

`sparse_chip`, the wind and composite fallbacks and `source_outside_chip` are facts about a run and are shown as notes. Flags of
older runs stay in the database and are hidden when they are read.

**Check on fresh images.** Three things above were put together on the same scenes that they were tested on: the merged ground
warning, a warning for a flare within 300 m of the source, and the comparison of places for ML. They were checked again on the 1,471 scenes of
§8.7 (428 plumes of 2 t/h or more, 1,043 plume-free days, none used before), at 10 and 5 km, with one reference day and with the
composite. Definitions, pass marks and what follows from them were written down first, with checksums. Two additions were made before any
result about a warning was seen: a flare counts only on the target day (the old scenes never supported the reference day), and the composite,
with the same marks. By then the hits of §8.7 were known. *Found* here means a mask at the source that also touches UNEP's outline, the stricter count of §8.7: 181 instead of 192 of the 428 plumes
with the composite at 10 km, 130 instead of 142 with one day. The masks of both runs are identical in all 1,471 scenes. Here too
the 59 scenes with an image edge were run again (§8.7), and the numbers below are from after that: the three warnings that passed still pass, and the flare still fails. The 8 plume-free days
on which UNEP does list a plume (§8.7) are still counted as plume-free here, as the rules were written before that was known.

| | One day, 10 km | Composite, 10 km | One day, 5 km | Composite, 5 km | |
|---|---|---|---|---|---|
| "Looks like ground" on false marks, no source | 710 of 892 | 739 of 953 | 580 of 756 | 625 of 843 | |
| … on right marks | 11 of 53 | 13 of 67 | 19 of 92 | 25 of 111 | |
| … difference in points (95 %) | 59 (46 to 70) | 58 (46 to 69) | 56 (48 to 64) | 52 (39 to 62) | **passed** |
| "Looks like ground" on false marks, at the source | 34 of 122 | 50 of 133 | 40 of 106 | 40 of 124 | |
| … on right marks | 9 of 130 | 13 of 181 | 10 of 138 | 12 of 179 | |
| … difference in points (95 %) | 21 (11 to 32) | 30 (20 to 41) | 30 (21 to 39) | 26 (15 to 37) | **passed** |
| Plumes found with a flare at the source | 3 of 7 | 4 of 7 | 3 of 7 | 4 of 7 | |
| … without | 127 of 421 | 177 of 421 | 135 of 421 | 175 of 421 | **failed** |
| ML mark on the same spot as physics, right marks | | | 48 of 77 | 49 of 77 | |
| … marks on plume-free days | | | 20 of 132 | 13 of 132 | **passed** |

- **Ground:** one warning, with and without a source.
- **`possible_reference_contamination` at a given source** stays out: false and right marks carry it equally often with the composite (21 of 133 and
  29 of 181 at 10 km), with one day the false ones a little more often (28 of 122 and 20 of 130).
- **Flare:** no warning. Seven days are too few to say much (20 were asked for), but nothing points to missed plumes. It stays a note.
- **`blind_ground`** had no pass mark here, because it seemed settled. Its old result did not repeat: plumes were found on 12 of 43 days with it
  and 118 of 385 without (10 km, one day), 21 of 43 and 160 of 385 with the composite. So it is a note too. This was decided after looking.
- **Comparison image unusable:** few cases, same direction. One plume found on 10 such days against 129 of 418 (10 km, one day); with the composite, whose
  days are not checked one by one, 5 of 13 against 176 of 415. It rests on the check by eye in §7.
- **Not at your source:** of the marks more than 1 km off, 0 of 228 and 0 of 201 touch UNEP's plume (10 km, one day and composite), 1 of 158 and 0 of 149 at
  5 km. Between 300 m and 1 km it is 22 of 74 over the four runs.
- **Very large false rates.** Of the false marks above 100 t/h at the source (§8.7), "Looks like ground" catches 15 of 20 (10 km) and
  10 of 13 (5 km) with the composite, 2 of 9 and 1 of 5 with one day. Counted afterwards, not part of the test.
- **All together,** at the source with the composite at 10 km: 53 of 133 false and 16 of 181 right marks carry a warning. With the flags of
  ALGO 13 it was 122 and 157.

A mark without a warning is still no proof: 80 of those 133 false marks carry none. The images are new, but the places are not, and the four runs share
the same images, so they are not four confirmations.

**Recounted for the review.** Every count of the second table and of the list below it was reproduced from the raw data with separate scripts.
Resampling whole sources instead of 0.5° cells moves the limits of the ground rows by at most 2 points. Masks, rates and all other values of
the version before and after are identical in 147 scenes at 10 km and 60 at 5 km (133,131 values). What the recount added:

- **Runs that mark nothing.** The counts above are about marks. Without a source, `possible_reference_contamination` was also raised where nothing
  was marked, because any blob in the reference counted: 170 of 191 such runs (one day) and 101 of 110 (composite) at 10 km, 342 of 367 and
  235 of 248 at 5 km. The Lab would have shown "Looks like ground" although nothing was marked. It is now asked only about a mark. Older runs show it only if they were
  made after the rule of §7 (ALGO 8), marked something and used no source. Repeated on 147 scenes at 10 km and 60 at 5 km: it is gone from
  83 of 103 runs without a source and a mark, and unchanged on 185 of 518 with a mark. No value and no other flag moved.
- **Strong plumes.** With a source, none of the 12 to 14 right marks over 20 t/h carries the ground warning at 10 km, and 1 of 28 at 5 km (both runs
  together). None of them was flagged because the signal passes the end of the conversion table. The strongest is 77 t/h, so what happens to much larger plumes is not known.
- **Each ground flag alone.** None is harmful. The weakest is `surface_correlated` at a given source: with the composite at 10 km it is the only
  reason on 4 false and 4 right marks (`surface_change`: 22 and 5).
- **"Visible from (simulated)"** (§8.5). The counts in its tooltip (up to ALGO 18, since then those of §8.12) are plumes *found* with the composite at 10 km: 72 of 120 above the upper rate, 49 of 98
  between the two, 22 of 104 below the lower one. The other 106 plume days have no such rates, mostly because of wind (62) or bright ground
  (43). With one day it is 42 of 84, 37 of 94 and 29 of 144.
- **Noise floor.** With the composite and its own floor (v5) 142 of the 181 right marks lie at or below it, and only 81 of the 133 false ones.
  So it can't separate them. At Korpezhe (floor 6.0 t/h) and Hassi Messaoud (5.8 t/h) most right marks lie above it: only 10 of 26 and 6 of 13 lie
  at or below. The 7 false marks there are too few to compare.

**Not tested:** TROPOMI screening, and whether the composite reference's own notes mean anything.

### 8.9 A composite without its bad days, and the hint once more (2027-01-01, ALGO 17)

**Questions.** (1) Should the composite leave out the days that fail the pixel check of §7? On the scenes of §8.7 this lowered the false rates above
100 t/h from 20 to 13, which was noticed after that test. (2) Should the hint `possible_plume` (§8.5) come back, now that the reference is a composite?

**Method.** As in §8.7: the shipped `analyze()`, the Lab's box of 10 and 5 km around the source, one seed, intervals from a bootstrap over 0.5° cells. Version B
is ALGO 16; version A is the same without the bad days and with one reference day where fewer than three remain. The list, by a fixed seed:

- 377 plumes of ≥ 2 t/h (163 of ≥ 5 t/h) at 56 sources in 25 cells, at most 20 per source;
- 877 plume-free days: UNEP read the image, at least 98 % of it is clear, and none of UNEP's sensors has a plume within 10 km that day;
- 224 days of 2025 and 2026 at the three sources in western Turkmenistan where most of the large false rates of §8.7 lie. UNEP's table ends in 2024, so nobody
  has read them. They count only for rates above 100 t/h; UNEP's highest of 2,176 plumes in that region is 77 t/h.

*Large* is a mask at the source with a rate above 100 t/h on a day without a plume. No image within 10 km on that day had been used before in any role. Scene
list, pass marks, code and report were fixed with checksums before the first download, and the report was run once, after all 1,478 scenes had finished in both versions at
both sizes. SHA-256 of the pass marks: `f05bdef94df22bb99d44d6f13137d3e242a8bdd9308fc9d5c88e842fa3f6b8ea`, of the scene list:
`5d3ca6acfe056b75001b3f765eed8f9569c96a0e47b71a15893a817cfbf9d989`. The main counts were computed again with a separate script. The image edges of §8.7 change nothing here:
all 22 affected cases were run again the way the app reads them, and no mark moved.

**Test 1: adopted.** All six had to hold.

| | Criterion | Result |
|---|---|---|
| 1 | 10 km: large false rates at least 20 % fewer, sign-flip p < 0.05 (days of one degree and quarter flip together) | 35 → 19 (−46 %), p = 0.016 |
| 2 | 10 km: plumes hit, one-sided 95 % limit above −3 points | +2.4, limit +0.7 |
| 3 | 10 km: false hits, one-sided 95 % limit below +2 points | −0.5, limit +0.7 |
| 4 | 10 km: median rate / UNEP 0.6 to 1.4, robust log-scatter at most 0.10 higher | 0.88; 0.50 instead of 0.48 |
| 5 | 10 km, outside western Turkmenistan: at most 2 more large false rates | 3 → 1 |
| 6 | 5 km: not more large false rates, plumes at most 2 points down | 23 → 17, +1.6 |

| Mask at the source | With all days | Without the bad days | Difference in points (95 %) |
|---|---|---|---|
| **Large, days without a plume, 10 km** | **35 of 1101** | **19 of 1101** | **−1.5 (−2.8 to −0.3)** |
| … of these read by UNEP as plume-free | 15 of 877 | 6 of 877 | −1.0 (−2.0 to −0.2) |
| Plumes ≥ 2 t/h, 10 km | 158 of 377 | 167 of 377 | +2.4 (+0.4 to +4.7) |
| Plume-free, any mask, 10 km | 135 of 877 | 131 of 877 | −0.5 (−1.9 to +0.9) |
| Large, days without a plume, 5 km | 23 of 1101 | 17 of 1101 | −0.5 (−1.6 to +0.4) |
| Plumes ≥ 2 t/h, 5 km | 168 of 377 | 174 of 377 | +1.6 (0.0 to +3.3) |
| Plume-free, any mask, 5 km | 132 of 877 | 124 of 877 | −0.9 (−1.8 to +0.1) |

The list holds many days from western Turkmenistan on purpose, so 35 of 1,101 is not the rate anywhere else.

*Looked at after the result, so a description and no test:*

- **The gain is uneven.** One source gives 11 of the 16 fewer (15 → 4). Without it the count is 20 → 15 (p = 0.41); without any other source
  p stays below 0.03. At 5 km the fall alone is within chance (p = 0.24).
- **It rests on one place** (counted in review). Without that source and its neighbour 4 km away it is 18 → 12 at 10 km (p = 0.27) and 10 → 11 at
  5 km, so the whole fall at 5 km comes from there. The test counts each quarter of a year at a place separately; if each place counts once, p is 0.25. So the test
  shows fewer large false rates for this place and not for others.
- **It comes mostly from the fallback.** Where fewer than three days pass, large false rates go from 20 to 6 of 144. Where a composite of fewer days remains, 12 → 10
  of 425 large ones and 60 → 67 of 141 plumes. In 746 runs every day passes and nothing changes.
- **By eye** (all 45 scenes where a plume or a large false rate changes), the 22 large marks that are gone follow wet or dark ground, shorelines and a salt basin that
  floods, two of them fields; the days left out are clouded, cut off or flooded differently. Six large ones are new, all on ground.
  Of the four plumes no longer hit, two had been hit by a mask on ground (243 and 63 t/h where UNEP has 27 and 18).
- **Mostly those that carried a warning are gone.** "Looks like ground" stood on 28 of the 35 and stands on 9 of the 19, so the large false rates *without* a warning went from
  7 to 10 (5 km: 4 to 7). The warning itself still separates, but less: 37 of 131 false and 17 of 167 right marks (before: 50 of 135 and 16 of 158). So false marks *without* it went
  from 85 to 94 of 877 plume-free days, and where the run uses a single day from 4 to 12 of 92. "Comparison image unusable" is raised on 57 instead of 114 of the 1,478 runs.

*Checked in review.* All counts above, both tests, and the checksums were computed again from the raw results with separate scripts, and they agree. The scene list
has gaps: 22 of the scenes stood on an older reserve list (nothing suggests that one had been opened), 2 fall on a day that UNEP used as its own background image, and one
lies 9.98 km from an older image where the rule says 10. Without these 25 all ten marks come out the same. Runs *without* a source point, which the test leaves out, were compared on
the same 1,478 scenes at 10 km: where no day is left out nothing changes; where one is, the strongest blob is often another one (no overlap in 239 of 558 runs with fewer days and
108 of 136 with a single one), and rates above 100 t/h on days without a plume fall from 170 to 139. That is a comparison, no test.

**Test 2: rejected, the hint stays out.** Judged with version A, which ships. Counted where the hint can appear: nothing marked at the source and a score available.

| | Criterion | Result |
|---|---|---|
| 1 | 10 km: at least 2.5 times as often on plume days as on plume-free days at the same sources, 95 % limit above 1.5 | 3.4 times (2.3 to 5.4), holds |
| 2 | 10 km: on all plume-free days, one-sided 95 % limit below 10 % | 10.5 % (74 of 702), limit 13.8 %, **fails** |
| 3 | 10 km: at least 2 times with any one cell left out, and more often at more sources | 3.0 times; 21 sources against 3, holds |
| 4 | 5 km: at least 2 times as often, 95 % limit of the difference above 0 | 3.7 times, limit +8.4 points, holds |

So the hint does carry information: it comes up on 76 of 204 plume days with nothing marked. But it also comes up on about one plume-free day in ten (on the scenes
of §8.7 it was 6.5 %, 54 of 830, with this version), and the rule set beforehand rejects it at 10 % or more. With all days in the composite it is 9.3 % with a limit of 12.6 %: that fails the same mark, but
the rule would have called it undecided, not rejected. Either way it stays out. A stricter cut may do better and would need new scenes, as these are now opened.

**What this does not show.** The images are new, the places mostly are not: 54 of the 56 plume sources lie within 5 km of a place looked at before. A source position was always given. UNEP's
plume-free days may hold small plumes. And large false rates are fewer, not gone: a rate above 100 t/h without a warning is still no proof.

### 8.10 Calibration on 140 published plumes (2027-01-01, baseline v5.5)

**Question.** How far are our rates from published ones, and how sure is that? Baseline v5.4 rests on ten events, the minimum the harness accepts, and two of
them are doubtful. It also pins one reference day per event, while the Lab uses a composite since ALGO 15.

**Events.** The 17 of §8.2 and 123 new ones in `scripts/data/calibration_events.json`. The new ones were drawn from UNEP's table with a fixed seed: 5 t/h or
more, at most 3 per source with the old ones counted in, out of 805 plume scenes that the tests of §8.5 to §8.9 had already opened (8 of the reference images used were new).
The draw used UNEP's fields only. Goal, pass marks, counting rule and estimators were written down before the run,
but not blind: 113 of the 123 new rates were already stored from those tests. So the first mark below could hardly fail, and the rate classes come from a look at those rates.
UNEP lists some places under several source numbers a few metres to a few hundred metres apart. Merged within 500 m, the 140 events lie at 62 places instead of 75 sources, with up to seven
events at one of them.

**Method.** The shipped `analyze()` as the Lab calls it: MBMP, composite, a box of 10 km around the source (`--config lab`, the default). An event counts by the rule of §8 item 7:
the mask overlaps UNEP's outline, or is at the source where there is none, and at most 20 % of its pixels lie outside the range in which the conversion to a column is trusted. The
rule never looks at the published rate. Intervals are 95 % and resample whole sources (10,000 draws), because events at one source share ground and reference days.

| | v5.4: 17 events, pinned reference | **v5.5: 140 events, Lab settings** |
|---|---|---|
| Counted events, sources | 10, 10 | **75, 51** |
| Median ours / published | 0.82 (0.49 to 1.78) | **0.84 (0.76 to 0.91)** |
| Slope through the origin | 0.95 (0.67 to 1.28) | 1.09 (0.88 to 1.47) |
| Theil–Sen slope | 0.70 | 0.79 |
| Robust log-scatter (dex) | 0.29 | 0.20 |
| Spearman ρ | 0.36 (p 0.31) | 0.55 (p < 0.001) |
| Published rate within our σ | 30 % | 52 % |
| … within both σ combined | 50 % | 69 % |
| Factor that holds 68 % / 95 % of the events | 2.5 / 2.8 | 1.7 / 3.5 |

| Written down before the run | Result |
|---|---|
| At least 50 counted events at 25 sources, interval of the median within ×/÷ 1.20 | 75 at 51, ×/÷ 1.11: holds |
| Median moves by less than 5 % without any one source, and without marib and rub-al-khali | −0.3 % to +1.3 %, and 0.0 %: holds |
| The 17 old events give v5.4 again with their pinned settings | every rate identical: holds |
| An interval that excludes 1 is written down as a bias and not corrected | it does; written down, but not as a bias of our method, for the reason below |

Counted by place instead of by source number, the 75 events lie at 44 places. The interval of the median is then 0.76 to 0.92, and leaving out one place moves it by −1.2 % to +2.1 %.

**The median is 16 % below UNEP's rates. The way the events were chosen can explain part or all of it, so it is no proof that our method reads too low**, and no correction factor
follows from it. This was worked out after the result; the plan would have called the 16 % a bias. Chance alone is unlikely, since the interval excludes 1. The wind is not the reason: with UNEP's
wind in our formula the median is 0.82. Two ways of choosing the events act on it, in opposite directions:

- *The cut at 5 t/h is on UNEP's rate*, which is itself uncertain by 37 %. Small plumes are more frequent than large ones, so more rates are lifted over the cut by their error than pushed
  below it, and a method without any bias then reads too low against them. How much depends on how fast plumes get rarer with size and on how much of UNEP's error is shared with ours, which comes
  from the same image. If the share of plumes above a rate q falls as q^−k, the median ratio is exp(−k·s²·(1 − c)), with the error s = 0.36 of the logarithm and the shared part c of s². With the sizes of the
  events drawn here (k = 1.7), the cut alone gives 0.80 if none of the error is shared and 0.90 if half of s² is; with the sizes of all of UNEP's 4,129 Sentinel-2A/2B rates (k = 1.0) it gives 0.88 and 0.94.
- *Only plumes we find can count*, and one whose signal came out weak is found less often. That lifts the median, in simulations that give about the share found below by 0.01 to 0.08, depending on what
  the chance to be found follows.

Both together: in simulations a method without any bias reads 0.82 to 0.94 on such a list if none of UNEP's error is shared with ours, and 0.91 to 1.00 if half of its variance is. So the list explains 6 to 18 % in
the first case, which can be all of the 16 %, and 0 to 9 % in the second, where a part remains. How much is shared is not known. Seen the other way round, a bias of ours anywhere between about 25 % too low and 11 % too high fits these data. To narrow it down takes events whose
published rate has nothing to do with the choice. The slope depends on a few large rates; use the median.

**Found plumes and ratio by size.** Both rates are noisy, so sorting by one of them makes a trend by itself: without any bias the ratio falls with the published rate and rises with ours. The
geometric mean treats both alike, except near the cut, which is on the published rate only: its lowest class reads 0.86 to 0.94 in simulations without bias. So no row
by itself says that we read too low or too high at that size.

| t/h | Found | Ratio by published rate | by our rate | by the geometric mean |
|---|---|---|---|---|
| 5 to 8 | 33 of 71 | 0.85 | 0.85 | 0.70 |
| 8 to 12 | 19 of 32 | 0.69 | 0.85 | 0.88 |
| 12 to 20 | 14 of 24 | 0.79 | 0.93 | 0.86 |
| 20 and more | 9 of 13 | 1.06 | 1.69 | 1.17 |

Below 5 t/h are 24 of our rates and 9 of the geometric means; they are in no row.

**The 65 events that do not count.** In 46 the mask misses the published plume, in 15 more than 20 % of it lies outside the valid range, and 4 have no mask. In 14 of the 15 the mask does not touch the source
either, so in up to 60 of the 65 it is another object. What the Lab shows for them: 4 times "no plume", and 61 times a rate that cannot be taken for the plume's, up to 563 t/h. 57 of the
61 carry "Not at your source" and one "Looks like ground, not gas". Three carry no warning (algeria-2018-08-22-12fe, algeria-2024-08-22-9c1c, turkmenistan-2023-03-25-a92a): there the mask is within 71 m of the source and still beside UNEP's outline.
So everything above about the size of the error holds for a rate at the published plume, which was about one run in two.
Counting every mask, wherever it lies, gives a median of 1.06, and the factor that holds 95 % of the events rises from 3.5 to 12.

*Looked at after the result, so a description and no test:*

- **The median hides two opposite errors.** Masks of fewer than 30 pixels read 0.51 of the published rate (22 events), 30 to 100 pixels 0.82, 100 to 300 pixels 0.99, 300 to 1,000
  pixels 1.26 (7), and the three above that 4.6. Our mask covers a median 14 % of UNEP's outline. Nine masks lie mostly outside it and read 2.7 times too high; the other 65
  read 0.77. Part of this is the sorting effect above, since a mask that is large by chance also gives a high rate. Still, the size of the
  mask is known at run time, so it could make the stated uncertainty more honest. That needs its own test.
- **By eye** (the six events furthest off). The two highest (7.0 and 4.6 times UNEP's rate) are one source in western Turkmenistan: the mask follows ground around the source that was wet or dry on
  another day, only 3 % of it lies inside UNEP's outline, and no ground warning is raised. They count because the rule asks for any overlap. So does
  united-states-of-america-2024-02-04-778a (4.2 times, 2 % inside). The low ones are masks
  of 12 to 22 pixels at the source that catch only the core of the plume, two of them on ground that varies as strongly as the gas.
- **By eye, drawn at random** (in the review of this section, with the ratios in sight). Of 12 counted events the mask lies on the plume in 10, and 2 are doubtful. All 8 uncounted ones are rightly left out; in 3 of them the
  plume is plain to see in our own data and the mask picked something else. Together with the events furthest off, 6 counted masks look like ground or a flare. Without them the median is 0.82.
- **How much the overlap rule matters.** Asking for half of the mask inside the outline leaves 66 events at 48 sources: median 0.79 (0.69 to 0.88), slope 0.93 (0.80 to
  1.01), 95 % within a factor of 2.6. So the median stays below 1 and is a little lower, and the slope above 1 comes from masks that spill over. The rule was fixed
  beforehand and stays for v5.5.
- **The uncertainty.** 69 % of the events agree within both σ combined, as they should. That is no proof for our σ alone, since the two rates share the image.
  Single rates stay uncertain: of those that count, one in three is off by more than a factor of 1.7, one in twenty by more than 3.5.

**Rates that are not UNEP's reading of the same image** (`scripts/data/independent_events.json`, baseline v5.5-independent). Listed before any result, run after the 140. Two rates from one image can agree and both
be wrong, so this is the more independent check, and the weaker one: few events, and a leak can change in between. No outline is used here, so a mask counts when it is at the source.

| Published rate from | Counted | Median ours / published | Factor that holds 68 % |
|---|---|---|---|
| EMIT, EnMAP or PRISMA at the same source within 3 hours, 5 t/h or more | 7 of 24 | 0.93 (0.65 to 1.26) | 1.6 |
| Papers: Varon 2021 and Pandey 2023 from the same Sentinel-2 image, Guanter 2024 (satellite not recorded in our notes) | 4 of 6 | 0.97 (0.71 to 1.53) | 1.4 |
| Metered releases of 5 t/h or more | 2 of 2 | 1.14 and 0.44 | |
| All of these | 13 of 32 | 0.93 (0.71 to 1.17) | 1.5 |

- **No contradiction, and no confirmation.** The interval holds 1 as well as 0.84. A bias of a factor of 1.5 would probably have shown (in 66 to 88 % of simulated repeats, depending on its
  direction and the spread assumed), one of 16 % mostly would not (23 to 40 %). The cut is on the other satellite's rate here, so it lowers the ratio in the same way.
- **The 24 pairs are 21 satellite measurements**: three of them belong to two Sentinel-2 images each. The seven that count are seven different ones.
- **The satellite row leans high.** The leaks change: in the seven images where we find the plume, UNEP's own Sentinel-2 rate is 1.3 times that of the other satellite, over all 24 it is 0.91 times. We find
  a plume more easily when it is strong at that moment, which would explain it, but with seven images the difference can be chance (p = 0.07 to 0.13).
- **Seven of 24 is few.** In nine of the 24 images UNEP itself reads less than 5 t/h from Sentinel-2. Of the other 15 we find 6, against 75 of 140 above (also 75 if
  only masks at the source count). With so few that may be chance.
- The two leaks of the Russian pipeline (269 and 195 t/h) do not count because a third of the mask lies above the range in which the conversion to a column is trusted. So the strongest plumes are missing in this calibration.
- Of three metered releases below 5 t/h, left out of the medians as planned, one is found (3.2 for 3.5 t/h).

**To repeat it.** Earth Engine's answers are kept in `data/calibration_cache/` (2.8 GB, git-ignored), so after a change of the masks one command gives the whole table again without a download:

```
uv run python scripts/calibration_harness.py --offline --compare 5.5
```

(Since §8.12 `--compare 6.1`. Baseline v6 has the same values as v5.5, frozen with the lookup table of §8.11.)

It names every event whose rate, σ, mask, flags, reference days or counting changed, and says first if the two runs differ in the event list, the settings, the lookup table or UNEP's table. If a
change asks for an image that is not in the cache, or an answer in it is damaged, the run stops and says so. Without `--offline` such answers are fetched, which needs an Earth Engine login. The cache notes
which bands, pixel size and collections it was made with and is refused under others; a change of the fetching code beyond these needs a higher `_FETCH_VERSION` in the script. An event whose
analysis fails ends the run with an error and keeps it from being frozen. `--freeze-as 5.6` writes a new baseline and never over an old one.

**What this does not show.** The scenes had been opened in earlier tests, in which the composite was chosen, so the share found is no fresh estimate. UNEP chose which plumes to publish.
122 of the 140 events lie in Turkmenistan, Algeria, Kazakhstan, the United States or Yemen. Nothing here is about images of Sentinel-2C or rates below 5 t/h.
The second list opened 12 target images that no test had used, and reference days around them: they are no longer available as unused scenes.

### 8.11 Sentinel-2C against 2A and 2B (2027-01-01, ALGO 18, LUT v6)

*Since ALGO 19 the source test decides for 2C as well. With it 2C finds as large a share as 2A and 2B, and its rates read above UNEP's instead of below (§8.12). The numbers of this section are those of ALGO 18, except for the ML scan, which has not changed.*

**Question.** Does the Lab find plumes in 2C images as often as in 2A and 2B images, are its rates as close to UNEP's, and which days may a 2C image be compared with?

**The curve.** §2. By the tables the same methane gives 83 % of 2A's signal and 109 to 112 % of 2B's. In December 2024 2C flew 27 seconds behind 2A, and UNEP lists two plumes for both.
Inside UNEP's outlines 2C shows 0.74 and 1.00 times 2A's signal, each with an error of 0.2 to 0.25. That fits 0.83, but two weak plumes cannot tell it from 0.75 or 0.92.

**Which days to compare with.** Measured on practice images only: 111 plumes of 2 t/h or more and 80 days without a listed plume of 2C in 22 half-degree cells that are not in the test
below, and 127 pairs of a 2C and a 2A image 27 seconds apart.

| Reference of a 2C image | Plumes found | Unlabelled days marked | Median rate / UNEP |
|---|---|---|---|
| **composite of 2C days (shipped rule)** | 62 of 111 | 6 of 80 | 0.94 |
| composite of the nearest days of any satellite, each with its own curve | 61 | 4 | 0.82 |
| the same, all with 2C's curve | 59 | 4 | 0.83 |
| one 2C day (median 10 days away) | 48 | 7 | 0.83 |
| one 2A or 2B day (5 days away), own curve | 47 | 9 | 0.96 |

- **The composite stays with its own satellite.** Other satellites bring days twice as near, but no more plumes (minus 1 to minus 3 points, 90 % interval about -16 to +6).
- **A single day for a 2C image may be a 2A or 2B day**, at the price of 5 days that `rank_references` always charged. The other filter adds 10 % noise against a 2A day and none against a 2B day.
- **A 2A or 2B image never gets a 2C day by itself.** In a small check of such images with a plume in UNEP's table, fewer were marked against a 2C day twice as near than against a day of their own satellite: 25
  against 33 of 80 (p = 0.10), and 25 against 30 of 72 (p = 0.30) when the review matched the days again. That is no proof of harm, but 2C was not shown to be as good there, and this way no automatic 2A or 2B
  result changes. Pinned by hand a 2C day is allowed; the Lab then says so, and names the satellite of the reference. (The `CH4_ANOMALY` quicklook on the map averages the days of all satellites, as before.)
- *Seen on the way, not changed:* inverting a single day of another satellite with the **target's** curve is calmer than with its own (noise of 2A against 2B 0.115 instead of 0.174 mol/m²), because
  what it shows is ground and not gas. That would change 2A and 2B results, so it needs its own test.

**The test.** 450 plumes of 2 t/h or more and 247 days without a listed plume of 2C, against 237 plumes and 113 such days of 2A and 2B from the same half-degree cells (66), the same years (2025 and 2026) and the
same UNEP table, close in rate and season. 2A and 2B count 35 % and 65 %, because by the tables 2C's sensitivity lies there. "Found" means a mask at the source. 14 days without data in the 5 km box are left out
everywhere. Scene list, code, marks and what follows from them were fixed by checksum before the download for the test began. No place had been looked at on its test day before; 152 of the 1,047 cases lie on
images of which other ground, mostly 10 km away or more, had been downloaded for practice.

**How the rule came about.** The marks were set when the practice results were known. An earlier draft would have given 2C no rate after missing the four marks that it then missed. The final rule lets 2C ship with its
limits stated if all eight outer limits hold against 2A, against 2B or against both together, because a 2C as good as one of them is good enough to use. It was fixed before any test image was opened.

**Image edges.** Where a strip ends inside the box the image has no data. The app reads 0 there and leaves it out. The download written for the test stored about -214,748 instead, which the retrieval took for ground, so
the calibration constant of the whole box became 1. The review found this, and the 180 of 1,047 cases with such pixels in the image or its single reference day were run again the way the app reads them. All numbers here
are from after that. No mark and no limit changed sides. Since then `_fill_to_reflectance` turns every value below its own fill into the 0 that the app reads, with a test. The older tests were checked for the same fault: §8.7 and
§8.8 are corrected, §8.9 and §8.10 did not change.

For plumes found, the rate and days marked at 10 km the whole interval has to stay inside a mark or limit, for the rest the value itself. Intervals: 90 %, bootstrap over the half-degree cells.

| Box of 10 km | 2C | 2A and 2B | 2C minus the others | Mark for "as good as" | Outer limit |
|---|---|---|---|---|---|
| plumes found | 40 % | 46 % | -7 points (-12 to -1) | missed (-8) | holds (-20) |
| median rate / UNEP | 0.87 | 0.98 | ratio 0.89 (0.76 to 1.01) | missed (factor 1.3) | holds (1.5) |
| scatter of that ratio (robust, ln) | 0.73 | 0.57 | +0.17 (-0.02 to +0.33) | missed (0.10) | holds (0.25) |
| unlabelled days marked | 11 % | 16 % | -5 points (-12 to +2) | holds (+10) | holds (+15) |
| rates above 100 t/h on them | 2 of 238 | 1 of 108 | 0 points | holds (+3) | holds (+3) |
| UNEP's rate inside our 5 to 95 % band | 61 % | 68 % | -7 points (-16 to +3) | holds (-10) | holds (-20) |
| box of 5 km: plumes found | 37 % | 46 % | -9 points (-15 to -2) | missed (-8) | holds (-20) |
| box of 5 km: median rate / UNEP | 0.87 | 0.97 | ratio 0.89 (0.81 to 1.04) | holds (factor 1.3) | holds (1.5) |

- **Result, by the rule: 2C ships with a rate, with its limits stated.** It is not shown to be as good as 2A and 2B together. All outer limits hold against the two together, also when any one cell, source or country is
  left out, and against 2B alone.
- **Against 2A alone 2C is clearly behind.** 2A: 53 % found (2C minus 2A: -13 points, -23 to -2), scatter 0.38 (+0.36, +0.09 to +0.52). Two outer limits fail there.
- **Against 2B alone the test does not decide.** 2B: 43 % found (-3 points, -11 to +3), scatter 0.60 (+0.13, -0.24 to +0.31). 2C's rates read lower than 2B's (ratio 0.85, 0.70 to 1.00), and the limit for that holds only
  just: without one of the cells, or without Iran, it fails. So 2C is not shown to be as good as 2B either. By its curve it should find a little more than 2B. Why it does not is unknown.
- **The rates.** They tend to be low, and scatter more, also at 5 km (0.74 against 0.54; +0.20, +0.05 to +0.39). Of the plumes found, half of the 2C rates lie within a factor of 1.7 of UNEP's (2A and 2B: 1.5), and 90 %
  within about 4 for all satellites. The Lab says what differs in a note on every 2C image. MBSP runs and proposals of the ML scan get a sentence of their own, because these numbers are not about them.
- **Practice promised more.** There the same rule had found 62 of 111 plumes with a median rate of 0.94. What counts is the test.
- **A single reference day is hardly tested.** 433 of the 450 plumes were read against a composite (40 % found). 17 got a single day, 15 of them one of 2A or 2B, and 4 of the 17 were found. No case was left without a
  reference.
- **The masks are on the plumes.** Looked at afterwards: 95 % of the 179 masks touch UNEP's outline (2A 98, 2B 87 %), 77 % lie at least half inside it (79 and 70 %). Of 13 drawn at random and looked at, 10 lie mostly
  inside the outline (64 to 100 %) and 3 mostly beside it (0, 3 and 16 %); two of those follow changed ground and read 7 and 8 times too much. In the review's own draw 10 of 12 masks lie on the plume and 2 are
  doubtful, and 5 of 6 missed plumes don't show in our signal. Both large rates on unlabelled days are changed ground.
- **Nothing moved for 2A and 2B.** The 350 cases give the same masks, rates and days with the code before this change. The calibration of §8.10 gives every event again (baseline v6), and so does its independent
  list (still v5.5-independent, no new file).
- **How well this tests the curve.** Read with 2B's curve the same 2C images give 12 % more methane (median 0.96 of UNEP's rate), with 2A's 19 % less (0.71). If 2C images are otherwise like the others, 2A's curve would
  read clearly too low. The test cannot tell 2C's curve from 2B's.
- **The ML scan reads 2C images too.** It was closed for 2C until its own two marks were checked, and both hold: a proposal within 300 m of the source on 12 % of the 2C plumes and 9 % of the others (+3 points, -1 to
  +7; mark -8), and on 1 of 247 and 1 of 113 unlabelled days. The scan always takes a single reference day, for 2C mostly one of 2A or 2B. It misses about nine of ten known plumes with any satellite.

**How sharp the marks are.** In 360 simulated tests per case, built from opened 2A and 2B scenes, a 2C exactly like the others is refused in 3 to 7 %, one exactly like 2B in 29 %, one with rates 40 % too high in 62 %, 60 % too
high in 94 %. Rates that are too low, which is what the test found, were not simulated. The marks for "as good as" would all hold in 23 to 45 % for a 2C that is as good, so missing them does not prove that it is worse.
The interval of the share found does leave out zero. (These simulations were not repeated after the correction of the image edges.)

**What this does not show.** UNEP's rates are estimates from the same images. Unlabelled days are not confirmed as plume-free. UNEP chose which plumes to list. Nothing here is about offshore images, plumes
below 2 t/h, MBSP or places without a known source.

### 8.12 A test at the source instead of the mask rule (2027-01-01, ALGO 19, baseline v6.1)

**Question.** In §8.9 the Lab missed 210 of 377 known plumes and gave a rate above 100 t/h on 19 of 1,101 days without one. The two pull against each other: a lower threshold finds
more plumes and marks more ground. Can a rule that uses the known source and the wind do better at both?

**Why plumes were missed** (on opened scenes). The mask rule judges pixels one by one. A faint plume stays scattered pixels, and a salt basin that flooded since the reference day
becomes one large blob. In the test below, 72 of the 173 plumes that the mask rule missed have a plume-shaped signal at the source once the ground is predicted better.

**The rule** (`methane/source_plume.py`; §3 has the steps). The B12 of the target is predicted from its other bands and from every reference day. What is darker than predicted is compared with
96 plume shapes that start at the source. The score is the best answer downwind minus half of the best one 60° or more away, in spreads of the same shape over the scene. A score of 4 is a plume,
or 3 where the mask rule marks the source too. Outline and rate then come from this signal. A mark of the mask rule at the source without such a score is dropped: no rate, the flag
`source_mark_rejected` and a note in the Lab. Without a source point or a reference nothing changes, so the noise floors of §7 still hold.

**Method.** As in §8.9: the shipped `analyze()`, boxes of 10 and 5 km around the source, one seed, intervals from a bootstrap over 0.5° cells, all settings made on opened scenes. Compared with ALGO 17.
The list, by a fixed seed:

- 324 plumes of ≥ 2 t/h at 239 places in 124 cells. 283 are from UNEP's newer table, which reaches into 2026. 114 of the places are more than 5 km from any scene of the last two tests;
- 700 days that UNEP read as plume-free, 298 of them at places of the first group;
- 299 days in western Turkmenistan that nobody has read, where most of the large false rates of §8.9 lie. They count only for rates above 100 t/h.

Everything below counts marks **at the source**. A mark elsewhere in the area still comes from the mask rule, can still read above 100 t/h, and carries the warning "Not at your source". **That part has hardly changed:** on the 999 days without a plume such marks read above 100 t/h on 84 days with ALGO 17 and on 79 with the source
test, the largest 1,030 t/h. At the source or elsewhere, it is 90 → 79.

No image within 10 km on that day had been used before in any role (but 26 were in the cache of §8.11, see below), and none of the possible reference days was reserved for §8.11. List, marks, both versions and the report were fixed by
checksum before the first download, and no result was looked at until all 1,323 scenes had finished in both versions at both sizes. One plume is left out because the image covers less than half of the
ground around it. SHA-256 of the marks: `0f9c3f93b1981a39c60b1c733834c6d34f3dfbadc7253c09e92156344ee8fdfd`, of the list: `c70a178247f68cd36530a69613c13f6fe777d20c9e1107f8cd36c151003e9755`.

**Checked in review.** All counts of the tables and all marks were computed again from the raw results with separate scripts, and all checksums match (that they are older than the first download rests on file times). The final
code was run again on all 1,323 cases and the 1,047 of 2C, at both sizes (5 km: the 1,033 that have data there): every mask, score, rate and ± is the stored one, bit for bit. Both versions had the same images, reference days and wind in every case. 26 scenes of the list were
in the cache of the §8.11 test at the same time, as reference days there; without them it is 144 → 195 of 304 plumes, 68 → 49 of 698 plume-free days and 6 → 0 large rates. Grouped by source, region or country, or with any one
cell left out (+16.4 to +18.4), the gain in plumes stays.

**The test was evaluated twice.** The first time, 838 of the 9,124 images in the test's cache held about −214,748 where the image has no data, the fault of the fast download that §8.11 describes ("Image edges"). Both versions were affected, the mask
rule more. The app itself reads 0 there. So every case was run again offline with such values read as 0, with the same scenes, marks, settings and code. The change was written down before the second run (SHA-256
`385f0dcd3ca8144c4c3999d9f3af48ad1db49b05204865ebc0da055f2f21bd5b`), but the first result was known by then. All eight marks held both times, and **the numbers here are from the corrected run**. At 10 km it changed a mark at the
source in 7 cases of ALGO 17 and in 1 of the new version:

| 10 km, ALGO 17 → with the source test | First run | Corrected |
|---|---|---|
| Plumes found, of 323 | 151 → 207 | 150 → 206 |
| Plume-free days marked, of 700 | 70 → 49 | 68 → 49 |
| Above 100 t/h at the source without a plume, of 999 | 6 → 0 | 6 → 0 |
| Median ours / UNEP | 1.11 → 1.28 | 1.13 → 1.28 |

Of the opened scenes that the settings were made on, 298 came from the same cache. Run again, no mark and no score changed, so no setting would have come out differently.

**Result: adopted.** All eight had to hold.

| | Criterion | Result |
|---|---|---|
| 1 | 10 km: plumes found at least 5 points up, one-sided 95 % limit above 0 | +17.3, limit +12.5 |
| 2 | 10 km: the same for marks that touch UNEP's outline | +20.7, limit +15.7 |
| 3 | 10 km: plume-free days marked, one-sided 95 % limit below +2 points | −2.7, limit −0.3 |
| 4 | 10 km: above 100 t/h at the source without a plume at least halved, sign-flip p < 0.05 | 6 → 0, p = 0.016 |
| 5 | 10 km: not more of these without a warning | 4 → 0 |
| 6 | 10 km: median rate / UNEP 0.6 to 1.4, robust log-scatter at most 0.10 higher | 1.28; 0.50 instead of 0.66 |
| 7 | 10 km: plumes of ≥ 20 t/h found not less often | 18 → 23 of 28 |
| 8 | 5 km: plumes not less often, above 100 t/h not more often | 148 → 208, 4 → 0 |

| Mark at the source, 10 km | ALGO 17 | with the source test | Difference in points (95 %) |
|---|---|---|---|
| **Plumes ≥ 2 t/h** | **150 of 323** | **206 of 323** | **+17.3 (+11.7 to +23.2)** |
| … 2 to 5 t/h | 70 of 187 | 104 of 187 | +18.2 (+11.3 to +25.4) |
| … 5 to 20 t/h | 62 of 108 | 79 of 108 | +15.7 (+6.1 to +26.6) |
| … 20 t/h and more | 18 of 28 | 23 of 28 | +17.9 (+4.8 to +33.3) |
| **Plume-free days** | **68 of 700** | **49 of 700** | **−2.7 (−5.4 to +0.1)** |
| … at places that also have a plume in the list | 45 of 298 | 32 of 298 | −4.4 (−9.6 to +1.3) |
| **Above 100 t/h at the source without a plume** | **6 of 999** | **0 of 999** | **−0.6 (−1.1 to −0.1)** |

| Rates of the plumes found, 10 km | ALGO 17 | with the source test |
|---|---|---|
| Median ours / UNEP | 1.13 (0.96 to 1.33) | 1.28 (1.18 to 1.43) |
| Robust log-scatter | 0.66 | 0.50 |
| More than 3 times off | 15 % | 10 % |
| UNEP's rate inside our 5 to 95 % range | 65 % | 73 % |
| Overlap of the outlines (intersection over union) | 0.11 | 0.35 |

**Limits that come with it**

- **The rates read higher than UNEP's here**, by 28 % in the median, and the interval leaves out 1. Sorted by UNEP's rate it is largest for small plumes (1.54 below 3 t/h, 1.07 above 20 t/h); sorted by
  our own rate, which is the one a user sees, it is the other way round (next point). It is large in Algeria (1.55). The cause was looked for afterwards, on
  the same plumes, by putting UNEP's outline in the place of ours and keeping signal, wind and formula:

  | Median ours / UNEP | our outline | UNEP's outline |
  |---|---|---|
  | 206 plumes found | 1.30 (1.18 to 1.40) | 0.95 (0.91 to 1.01) |
  | 114 plumes missed | none | 0.60 (0.47 to 0.67) |
  | all | | 0.84 (0.79 to 0.92) |

  (A single pass, so 1.30 instead of the 1.28 of the Monte Carlo. Three plumes could not be judged by the source test and are left out.)

  - *The outline is the main cause.* Ours has 15 % fewer pixels than UNEP's and holds 15 % more gas. One reason is that it is drawn on the same noisy signal that is then summed: it takes in pixels that noise has lifted and leaves out those it has
    lowered. On synthetic plumes that adds about 13 % (12 to 17) of the 37 % between the two columns. Two other ways in review
    agree roughly: 1,056 plumes of known rate put into real plume-free days read 16 % high when found, 7 % of it from this, and an outline from one half of the reference days with the rate from the other half points to about 13 %, loosely. In all
    that explains a quarter to a half of the gap. What makes up the rest is not known. Smoother, wider or narrower outlines move the median between 1.14 and 1.30, the best plume shape itself as the outline to 0.90, and none lowers the scatter. 27 % of our gas lies outside UNEP's outline. By eye, in several of the rates furthest off that is a round patch at the source.
  - *The plumes that are missed are fainter in our signal than UNEP's rate says:* inside the same outlines the plumes found read 0.95 and the missed ones 0.60. That is not our noise, as far as the synthetic plumes can tell: there both read the same (1.01 and 1.02).
  - *The wind is not a cause* (ours is 0.99 times UNEP's).
  - ALGO 17 drew its outline on its own signal too and read 1.11 on the plumes that both versions find, the new one 1.31.
  - It does not show on the 140 events below, where the same version reads 0.98. They come from UNEP's older table, from 5 t/h. The 15 such plumes of this test read 0.89, those of the newer table from 5 t/h 1.25.
  - *Sources that also leak on the reference days hide a part of it.* Over this list and that of §8.11 (1,010 plumes) the median is 1.26, and 1.38 where no reference day has a plume in UNEP's tables (404 plumes; on this list alone 1.44 instead of 1.28), 1.27 with one such day, and 1.05 and 1.09 with two and with
    more. Such plumes are also found less often, by both versions: 48 → 70 % with no such day, 46 → 61, 36 → 51 and 36 → 56 % with one, two and more.
  - **Nothing was corrected.** A factor from this list would be fitted to UNEP's reading, and the events that do not rest on UNEP read 0.88. An outline that is not drawn on the signal it sums is the thing to try next, in a test of its own.
- **The ± of a rate does not cover this. It is wide enough on average, but it sits too high, and for large rates it fails.** It holds the wind, the threshold, the formula and part of the noise. UNEP's rate lies within ±σ for 58 % of the plumes found,
  below for 33 % and above for 9 %. For the 5 to 95 % range it is 73 %, 21 % and 5 %. UNEP's rates are themselves uncertain by about 37 %. If both ± were right and independent, 56 % would lie within ours (68 % within both taken together; it is 68 %). So 58 % is no
  sign of a narrow ±; the lopsided 33 to 9 % is the fault. Both read the same image with a similar formula, so their errors are partly shared and this can't prove the ± right either. ALGO 17 had 47 % within, 31 % below and 21 % above.

  The error grows with the rate that *we* read. All 625 plumes found at 10 km, here and in the list of §8.11 (351 of 2A and 2B, 274 of 2C), sorted by our rate:

  | Our rate | Plumes, places | UNEP's rate / ours, median | the middle 68 % | the middle 90 % | UNEP's rate in our 5 to 95 % range |
  |---|---|---|---|---|---|
  | below 5 t/h | 211, 126 | 1.11 (1.01 to 1.24) | 0.70 to 1.80 | 0.59 to 2.71 | 81 % |
  | 5 to 20 t/h | 330, 168 | 0.71 (0.65 to 0.78) | 0.40 to 1.09 | 0.24 to 1.44 | 72 % |
  | 20 t/h and more | 84, 57 | 0.40 (0.22 to 0.62) | 0.10 to 0.97 | 0.07 to 1.16 | 42 % |

  - **The Lab showed the 68 % column under each rate at a source,** in t/h, beside the ± (ALGO 19; since ALGO 20 it has the range of §8.13 in place of both). Counted in review, after the result. On half-degree cells left out of the fit it holds 67, 67 and 63 % of the rates (the 90 % column 89, 89 and 86 %), so about what it says. Of the
    calibration events below it holds 66 and 90 of 97, of the independent ones 14 and 17 of 22; but most of these lie within 2 km of a place in the 625, on other days. At places that are new, it is 19 and 23 of 26, and 7 and 8 of 9.
  - It contains UNEP's own error, and it depends on which plumes are in the lists. They start at 2 t/h in UNEP's reading, which alone lifts the ratio for small rates, so "ours reads low below 5 t/h" is not shown.
  - From 20 t/h the lists disagree: the median is 0.64 on the new list (34 plumes), 0.12 for 2A and 2B (15) and 0.31 for 2C (35) in the other. Why is not known. With a warning about the ground or the comparison image UNEP's rate is an eighth of ours (22 plumes), without one 0.59 (62).
  - A mark of 20 t/h or more is no surer sign of a plume than a smaller one: 34 on plume days and 6 on plume-free days here, for 5 to 20 t/h 104 and 25.
  - *A constant factor would not repair it.* Dividing by 1.30 helps little here and makes it worse on the calibration events and the independent ones. A ± that depends on our rate is the thing to build, with a test of its own on new images (done in §8.13).
- **117 of 323 plumes are still missed**, among them 5 of 20 t/h or more. 16 of the 150 that the mask rule had marked are lost, so "does not look like a plume" is not proof of none (of its 68 false marks 43 go). By eye, UNEP's plume is plain in our signal in 6 of those 16; in the others the old mark was mostly a few pixels
  beside it.
- **False marks on clear days are not clearly fewer.** The fall from 68 to 49 of 700 is at the edge of chance (the 95 % interval ends at +0.1; sign-flip p, one-sided, 0.014 by region and quarter, 0.041 if each place counts once). In western Turkmenistan 5 instead of 3 of 46 such days are marked.
- **A false mark is now more often a believable one.** 24 of the 49 are new, and the rates are higher (median 10.8 instead of 5.4 t/h). By eye (10 of them) they are dark patches at the source, smoke and its shadow, a field downwind, and flares that
  burned on one day only. In review 80 pictures of the signal were judged without the key: of all 24 new false marks one looks like a plume, 5 perhaps, 18 do not; of 30 new finds drawn at random 23 do, 6 perhaps, one does not. So a look at the
  picture sorts out most of them. (One judge, who knew this section.) 39 of the 49 carry no warning (before: 50 of 68). A single round dark patch on clean ground can pass as a plume, and so can a new road or track through the source: on synthetic ground
  70 to 77 % of such patches and 83 to 90 % of such lines passed, but only 1 of 120 shifted shorelines.
- **The outline shown can be a scrap.** On 3 of the 206 plumes found, a piece of 5 to 63 pixels touches the source at the threshold shown, while stricter thresholds, where nothing touches it, outline 36 to 369 pixels. The rate and its ± come from
  all five thresholds and read 0.81 of UNEP's there. Found after the test, so not changed here. "Mask npx by k" in the Lab shows it.
- **A mark that nothing ties to the source but the plume shape is weaker.** Where no piece of the outline reaches the source, the pieces inside the best shape are taken (`source_linked` of the mask). Those are 12 of the 206 plumes found, but also 12 of the
  49 false marks. Without them it is 194 of 323 plumes and 37 of 700 days. Counted in review, after the result, so not used: a warning on such marks, or leaving them out, needs its own test.
- **Six large false rates are few.** The list was sized for the 19 of §8.9. Five of the six were dropped, one fell from 112 to 11.5 t/h. They come from 5 sources at 4 places: grouped as planned (region and quarter) p is 0.016, by source 0.03, and if each place
  counts once 0.06. At 5 km it is 0.06 as planned. So the direction is clear and the number alone is weak evidence.
- **Bad days were not in the test**, because UNEP's plume-free days are clear. On 344 clouded or changed days from opened scenes, which decided nothing, marks at the source fell from 24 to 5 % and rates above 100 t/h from 25 to 2.

**"Visible from (simulated)".** Its tooltip now gives how many of these plumes were found: 74 of 85 above the upper rate, 52 of 73 between the two and 30 of 68 below the lower one. The other 97 (50 found) have no such rates: 52 because the ground is too bright for
the simulation (24 found), 43 because the wind is above 6 m/s (24 found), 2 for lack of data. Over bright ground (`blind_ground`) the source test finds 24 of 52 plumes, where the mask rule found 16, and elsewhere 182 of 271 (134).

**Sentinel-2C.** The list above has no 2C image. So the rule was also run on the 1,047 test cases of §8.11, which were opened by that test and not used for any setting here. The marks were
written down before the first run and before the result above was known. These cases too were run again with the corrected images. All five marks hold for 2C both times, so 2C uses the source test too.

| 10 km | 2C, ALGO 18 | 2C, source test | 2A and 2B, ALGO 18 | 2A and 2B, source test |
|---|---|---|---|---|
| Plumes found | 179 of 450 | 274 of 450 | 106 of 237 | 145 of 237 |
| Unlabelled days marked | 26 of 238 | 26 of 238 | 17 of 108 | 11 of 108 |
| … above 100 t/h | 2 | 0 | 1 | 0 |
| Median ours / UNEP | 0.87 | 1.29 | 0.99 | 1.16 |
| Half of the rates within a factor of | 1.7 | 1.5 | 1.5 | 1.5 |

2C now finds as large a share as 2A and 2B together (61 %). Its unlabelled days are not marked less often (26 before and after, at 5 km 24 and 27). 2C has the larger gap to UNEP's rates.
(§8.11 weighs 2A and 2B by 35 and 65 %, this table counts them as they are.)

**Calibration** (§8.10 again with this version, baselines v6.1 and v6.1-independent). These events were opened before, and parts of both lists had been seen while the rule was built, so this describes and does not test.

| | v6 | **v6.1** |
|---|---|---|
| Counted events, sources | 75 of 140, 51 | **97 of 140, 57** |
| Median ours / published | 0.84 (0.76 to 0.91) | **0.98 (0.92 to 1.12)** |
| Slope through the origin | 1.09 (0.88 to 1.47) | 0.96 (0.86 to 1.09) |
| Robust log-scatter (dex) | 0.20 | 0.16 |
| Published rate within our σ, within both σ | 52 %, 69 % | 63 %, 77 % |
| Factor that holds 68 % / 95 % of the events | 1.7 / 3.5 | 1.5 / 2.8 |
| Other satellites, papers, metered releases: counted | 13 of 32 | 22 of 32 |
| … median | 0.93 (0.71 to 1.17) | 0.88 (0.64 to 1.25) |
| … published rate within our σ | 7 of 13 | 7 of 22 |
| … robust log-scatter (dex) | 0.18 | 0.41 |
| … factor that holds 68 % | 1.5 | 2.2 |

- 30 events count that did not, 8 no longer do.
- **Against rates that are not UNEP's reading of the same image it is not better.** More events count, but they scatter more, and the published rate lies within our ± for only a third of them. On the 13 that count with both versions, ours moved closer in six and further off in seven. mex-s-003 counts only now and reads 88 t/h for 11
  published, without a ground warning; usa-s-051 went from 9.7 to 31 for 9.5; Karaturun from 55 to 25 for 63.
- Of the 13 events of 20 t/h or more 8 count, with a median of 0.60. The 23 found in the new test read 1.07. That sorts by the published rate, and there the direction of the error is open. Sorted by our rate it is not:
  those of 20 t/h or more are mostly too high (above).
- As in §8.10, a median near 1 on a list cut at 5 t/h is not proof of an unbiased method.

**What this does not show.** UNEP's rates are estimates from the same images, and UNEP chose which plumes to list. Most places lie near one that was looked at before; of the 40 plumes more than 50 km from any, 22 → 25 are found, too few to say. A source position was always given: without one the Lab still uses the mask rule alone, with its misses and its large
false rates. Nothing here is about offshore sources or plumes below 2 t/h.

### 8.13 A range that depends on the rate (2027-01-02, ALGO 20)

**Question.** §8.12 found that the ± of a rate at a known source is the same share of every rate, while the error grows with the rate that we read: UNEP's rate lay in our 5 to 95 % range for 81 % of the plumes that we read below 5 t/h and for 42 % of those from 20 t/h on.
Can the Lab give a range that is right at every size of rate?

**What the range says.** Where UNEP's rate for the same plume, from the same image, lies: between its inner ends for two plumes in three, between its outer ends for nine in ten. **It is no interval around the true emission.** UNEP's rate is an estimate from the same picture,
so an error that both share stays hidden.

**Why large readings are so uncertain** (the 625 opened plumes of §8.12). The 84 that we read at 20 t/h or more are of two kinds. 34 are large in UNEP's reading too, and ours is 1.3 times theirs in the median. 50 are smaller, and we read them more than 5 times too high. The second kind is mostly a very dark mark:
where the mean signal in the outline is at least 5 times the noise outside, UNEP's rate is 0.16 of ours in the median (43 plumes), elsewhere 0.62 (41). How many of each kind a list holds is why the three lists of §8.12 disagreed (0.64, 0.12 and 0.31). Giving every list the mix of UNEP's whole table moves these
medians towards each other only in part. The rest can be chance in groups of 15 to 35 plumes, or something that was not found. Why some marks are too dark is not shown either; ground that darkened along with the gas would do it.

**The rule** (`methane/rate_range.py`). Each of the four ends is

`ln(UNEP / q) = a + b·ln q + c·max(ln(q/10), 0) + d·g(q)·(ln D − 1)`,

with q our rate in t/h, `g` rising from 0 at 5 t/h to 1 at 20 t/h, and D the darkness of the mark just described. It is a weighted quantile regression on 767 plumes found at 10 km on days that earlier tests had used, 142 of them (0.5 to 2 t/h, and 20 t/h and more) measured for this. Weights give them the mix of UNEP's Sentinel-2 table from 0.5 t/h on.
Lists that start at 2 t/h had made small rates look as if they read low. The size of the outline, the noise, the Monte Carlo's own ± and the way the mark is tied to the source add little once rate and darkness are in (interval score 1.88 to 1.91 on places left out, 1.89 without them). A rule without darkness was worse on places left out of the fit (2.06 against 1.90, difference −0.26 to −0.08).

| Our rate | Darkness | two in three | nine in ten |
|---|---|---|---|
| 1 t/h | any | 0.7 to 2.2 t/h | 0.6 to 4.1 t/h |
| 5 t/h | any | 2.2 to 6.6 | 1.3 to 9.6 |
| 10 t/h | 3 (usual) | 3.5 to 11 | 1.9 to 14 |
| 20 t/h | 2 | 10 to 21 | 5.6 to 26 |
| 20 t/h | 5 (usual at this size) | 3.7 to 20 | 2.2 to 26 |
| 20 t/h | 8 | 2.2 to 20 | 1.3 to 25 |
| 40 t/h | 5 | 7.5 to 38 | 4.5 to 48 |

**Method.** The shipped `analyze()` in a box of 10 km around the source, one seed. List, pass marks, rule with its code, and report were fixed by checksum before the first image was opened. Nothing was chosen afterwards.

- *Group A decides:* 549 plumes that UNEP published from Sentinel-2 at 0.5 t/h or more, all that the limits allow from 2 t/h on (at most 8 per source and 40 per half-degree cell) and 260 below. The list was drawn to hold no image that had served here in any role within 10 km (15 had, see below; four more come from an old reserve that was never opened, which the plan had meant to leave alone). Many sources leak on many days, so the list shares
  places with the fit, never days; the places more than 5 km from every plume of the fit are also counted alone.
- *Group B looks from outside:* 337 unused Sentinel-2 images taken within an hour of a rate by EMIT, EnMAP, PRISMA or Landsat of 1 t/h or more. That is another instrument, another image and another method, **but these rates were worked out by UNEP as well**. Ten of the 51 found ones are also in group A: the same plume on the same overpass, seen by Landsat. Without them the new range holds 49 and 83 %, the ± 32 and 37 %, the three rows 49 and 68 %. Rates from elsewhere exist for 8 places within two
  hours, too few to say anything.
- Only plumes that the Lab finds have a rate. Group A is weighted so that the whole has the mix of rates of UNEP's table, because the list holds more large plumes than there are. Intervals: 90 %, from drawing half-degree cells with replacement.

SHA-256 of the marks: `b3cced6ce8476658b942dfa3f0ca6ead2e6ea7f7f6623ff80479dc5493427eab`, of the list: `68f1ccde69eb8498d20755c0d7bc433d65063ebd241c091aefde4cf255aa5de4`.

**Result: adopted.** All 886 cases ran. In 7 the image ends at the source, so they are left out. In group A the Lab finds 258 of 547 plumes (174 of 288 from 2 t/h on), and every one has a range. All marks had to hold.

| | Criterion (group A, weighted) | Result |
|---|---|---|
| 1 | The two-in-three range holds UNEP's rate for 60 to 78 % | 65 % (58 to 70) |
| 2 | The nine-in-ten range for 83 to 97 % | 85 % (79 to 90) |
| 3 | Share below and share above the two-in-three range differ by at most 14 points | 15 and 20 % |
| 4 | Ours below 5 t/h: at least 52 and 76 % | 68 and 92 % (112 plumes) |
| | Ours 5 to 20 t/h: at least 52 and 76 % | 63 and 83 % (118) |
| | Ours 20 t/h and more: at least 45 and 70 % | 63 and 76 % (28) |
| 5 | Interval score better than that of today's ± and of the three rows of §8.12, for both ranges | −0.99 and −3.66; −0.25 and −0.63 |

| UNEP's rate lies in the two-in-three / nine-in-ten range | new range | the ± / the 5 to 95 % of the Monte Carlo | three rows of §8.12 |
|---|---|---|---|
| **Group A, all 258** | **65 / 85 %** | 55 / 70 % | 58 / 76 % |
| … below and above the two-in-three range | 15 and 20 % | 29 and 16 % | 23 and 19 % |
| … ours below 5 t/h | 68 / 92 % | 61 / 80 % | 62 / 82 % |
| … ours 5 to 20 t/h | 63 / 83 % | 57 / 73 % | 57 / 71 % |
| … ours 20 t/h and more | 63 / 76 % | 34 / 37 % | 53 / 78 % |
| … every plume counted once | 62 / 86 % | 52 / 66 % | 53 / 71 % |
| … more than 5 km from every plume of the fit (43) | 73 / 86 % | | |
| **Group B, another instrument, all 51** | **53 / 82 %** | 39 / 45 % | 51 / 73 % |
| … ours 20 t/h and more (10) | 40 / 80 % | 10 / 10 % | 90 / 90 % |

The reason found on the opened plumes shows again: of the 28 rates of 20 t/h or more, 21 come from marks with a darkness of 5 or more, and UNEP's rate is 0.12 of ours there in the median. For the other 7 it is 0.76. At 5 km, from the same images except for the comparison days of 18 cases, it is the same: 65 and 84 % of 260 plumes, with all marks held, and 55 and 82 % of 49 in group B.

**15 test images had been comparison days in the development run of this work.** The list of used images had been made before that run was finished. Their plumes had not been looked at. Without them the result is the same: 65 and 85 % of 253 plumes in group A, all marks hold, and 53 and 82 % of 49 in group B.

All counts were repeated with separate code, which gives the same numbers. The report stopped once, in group B, at a plume for which the source test was not available (one image to compare with, ground changed, 563 t/h, with warnings). Such a result has no range and keeps its ±, so it was left out and the report run again. Group A
had been printed before and is the same in both.

**On events that were opened long ago** (§8.10, not used for the fit, nothing decided by them). Of the 97 of UNEP's events that count, 96 have a range. The two-in-three range holds 60 of these 96, the ± 61, the nine-in-ten range 87 and the Monte Carlo's 78. The new range misses almost only upwards (34 above, 2 below). Nearly all of that is the
list: it starts at 5 t/h in UNEP's reading, and on the plumes of the fit the same cut alone moves the share above from 16 to 32 %. **So if something else says that a source is large, the range sits too low.** Of the 22 events whose rates do not rest on UNEP's reading of the same image (16 of them UNEP's too, from other satellites) it holds 10 and 16, the ± 7 and 14. The three rows of §8.12 held more on both lists (65 and 90 of 96, 14 and 17 of 22).

**Side questions**

- *Marks that nothing ties to the source but the plume shape* (`source_linked`, §8.12). On the newer list they were 6 % of the plumes found and 24 % of the false marks. On the list of §8.11 they are 11 and 14 %, so the pattern did not come back, and they get no warning. In the test UNEP's rate lies in the range for 56 and 83 % of the 32 such plumes, for all 258 it is 65 and 85 %.
- *Does looking at the picture help?* 72 marks of the list of §8.11, half of them on days without a listed plume, were judged from the signal without the key (one judge). Of the 36 real ones 14 look like a plume, 12 perhaps, 10 do not. Of the 36 others 4 do, 7 perhaps, 25 do not. In §8.12 it had
  looked clearer (23, 6 and 1 of 30 real ones). A look sorts out many false marks, but one real plume in four looks like nothing, so the Lab gives no such advice.

**Checked in review.** All marks and the tables were counted again from the raw results with separate scripts, at 10 and 5 km and without the 15 images: the same numbers. The checksums match a record kept outside, made before the first image was opened by the account of the thread that ran the test, and the shipped rule is the tested file. 80 random cases run again give the 19 stored values that were compared
(rate, outline, range, warnings and comparison days among them) bit for bit. A separate fit gives the same coefficients to 0.0005. If the places are drawn again, the ends of the two-in-three range move by 6 to 24 % (90 % intervals). The least firm end is the lower one of the nine-in-ten range for a large rate on a light mark (12 t/h for 40 t/h at a darkness of 2, interval 7 to 21). If each place counts once and the sizes are
weighted as in the marks, the test reads 63 and 82 % over all, and 50 and 65 % from 20 t/h on. Counted that way, which the plan didn't ask for, two marks would just be missed (83 % over all and 70 % from 20 t/h on for the wider range): the large rates rest on few places.

**Rates other than UNEP's reading of Sentinel-2, all that is opened** (177 cases: group B, 104 plumes of the fit, and the 22 independent events, six of which are metered or other authors' rates; 171 are other satellites' rates). The place was left out of the fit each time, and most are second readings of a plume that UNEP read from Sentinel-2 too:

| Our rate | Cases | below the two-in-three range | in it | above | in the nine-in-ten range |
|---|---|---|---|---|---|
| below 5 t/h | 59 | 5 | 32 | 22 | 52 |
| 5 to 20 t/h | 82 | 18 | 44 | 20 | 65 |
| 20 t/h and more | 36 | 12 | 16 | 8 | 23 |

**So about half of them lie in the range that holds two in three of UNEP's readings** (other satellites alone: 89 of 171, and 15 of 33 from 20 t/h on), and the Lab says so wherever it shows the range. On the 36 large ones the three rows of §8.12 held 26 and 28, with a range about ten times wide, where this one is about four times wide in the median. On 1,025 of UNEP's own rates, places left out, it is the other way round: this rule has the best score
(1.95, without darkness 2.11, three rows 2.16; from 20 t/h on 2.52, 2.99 and 2.98). A rule whose lower ends never lie above those of the rule without darkness would hold 24 of the 36, but 77 % of UNEP's large readings where it should hold two in three. It was made from these misses, so it needs a test on new images.

**Flares may be why large rates read too high** (seen in review, after the result; no test). A flare that burns on a comparison day and not on the day itself leaves the ground darker in B12, as methane does. Counted as burning: B12 above 1.0 within 120 m of the source. Of the 84 older plumes that we read at 20 t/h or more, 30 of 41
with a flare on any of these days read more than 3 times UNEP's rate, and 9 of 43 without; from 5 to 20 t/h it is 26 of 69 and 11 of 261. Of the 28 in the test, UNEP's rate is 0.10 of ours where a flare burned on a comparison day only (19), and 0.81 where none did (8). 35 plumes that were chosen for being large in UNEP's reading do not show it, and
hardly could. The cause is not shown: of the 9 older plumes with a flare burning on the day itself as well, 8 read more than 3 times too high, and an unlit flare can vent methane. If it holds, the rate itself could be put right and not only its range.

**Limits that come with it**

- **The wider range holds a little less than nine in ten.** 85 % in the test, and 90 % is the upper end of its interval. The Lab says "almost nine in ten". It is short for Sentinel-2C (79 % of 99 plumes, 12 above it and 8 below), and outside Algeria and Turkmenistan (80 % of 106). Both were seen after the result, so nothing was changed for them.
- **Against another instrument it is better than the ±, but not than the three rows it replaces.** Over the 51 plumes both do about as well (score 2.85 and 2.78). From 20 t/h on the other instrument's rate lies in the new range for 4 of 10 and in the row for 9 of 10. Five of the six misses lie below, all at marks with a darkness of 1.3 to 5.3,
  where the range is narrower at its lower end: there a light mark is no sign of a good rate. In the pictures four of these five marks are probably something else than the plume (changed ground, a platform, another direction), and one is unclear. So darkness tells how far our rate is from UNEP's reading of the same image (group A: score −0.18 with it, −0.28 to −0.07), and it is not shown that it tells how far it is from the true emission (group B: +0.17, −0.11 to +0.50; on 104 such plumes that had been
  opened before, the rule without it held a little more, 54 and 82 against 50 and 78 %). Ten plumes are few, the plume changes within the hour, and the other rate has its own error.
- **The Lab finds few of the plumes of group B:** 52 of 332, among them 29 of 61 of Landsat's and 11 of 164 of EMIT's. Why was not looked into. Where it marks an EMIT plume, EMIT's rate is 0.27 of ours in the median (11 plumes), so some of these marks may be something else.
- **The range takes for granted that there is a plume.** A false mark gets one too, and it looks like any other: for the 93 marks of §8.11 and §8.12 on days without a listed plume it starts at 0.8 t/h or more. Nothing here says how likely a mark is real. The Lab says "if this is a plume".
- **From 20 t/h on it is wide:** the upper end of the two-in-three range is 9 times the lower one in group A, where most such marks are dark, and about 4 times for the 36 large ones above, where most are light. That is what these readings are worth. The rate itself mostly lies at the upper end or just above it (above in 25 of the 28, by 3 % in the median), because the rate was not corrected, only its range.
- **It is made for the mix of plumes in UNEP's table.** At a source known to be large it sits too low (above). Above 60 t/h the factor stays that of 60 t/h, because there are too few such plumes. It was tested with the composite, not with a pinned day. UNEP's table has no Sentinel-2 plume from a landfill or a coal mine, so the fit knows oil and gas sites only: at the 13 landfill plumes of group B (10 places) the other rate is a third of ours, and the range holds 8 (the wider one 11). Two plumes of
  group B are at sea, and both lie outside the two-in-three range.
- **Nothing else changed.** Masks, rates and the Monte Carlo are those of ALGO 19: the calibration runs (baselines v6.1 and v6.1-independent) give the same values. The ± and the percentiles are still stored. Without a source point, or where the source test could not run, the Lab still shows the ±. A result from before ALGO 20 at a source says
  that its ± is too narrow and that a new run gives the range.

## 9. ML tier — a candidate ranker over the physics pipeline (Phase 5)

The ML tier is a **candidate ranker that feeds the human-review detection feed, never an
autonomous detector.** Physics (§1–§4) stays the load-bearing tier; the U-Net only proposes
scenes worth a reviewer's attention and does not change any reported column or flux.

### 9.1 Training dataset and the license wall

The model is trained on **CH4Net** (Vaughan et al. 2024, *Atmos. Meas. Tech.* 17, 2583–2593,
[doi:10.5194/amt-17-2583-2024](https://doi.org/10.5194/amt-17-2583-2024)): 925 hand-annotated
plume masks drawn from 10,046 Sentinel-2 images over 23 super-emitter sites — **all Turkmenistan
oil-and-gas** — with a 2017–2020 train / 2021 test split. Tiles are ~200×200 px with all bands
interpolated to 10 m; the masks were **annotated with MBMP guidance**, so the labels inherit
MBMP's blind spots (a model that beats an MBMP baseline on these labels ranks candidates better,
it does not necessarily see plumes MBMP cannot — see §9.2 once populated). The published dataset
lives on Hugging Face as `av555/ch4net`
([doi:10.57967/hf/2117](https://doi.org/10.57967/hf/2117)), ~9.8 GB, **CC-BY-NC-ND 4.0 and
gated**.

**License wall (non-negotiable).** CC-BY-NC-ND forbids redistributing derivatives and commercial
use. Consequently **nothing derived from CH4Net is ever committed to this repo or published** — no
imagery, masks, rebuilt chips, per-file manifests, or trained weights. Everything derived lives
under the git-ignored `data_dir/ml/`; the repo keeps only code, configs, and aggregate
metrics/provenance JSON. The trained model ships out-of-band (a `data_dir` path + settings), and
the ND term is recorded in the model manifest and blocks any future *public* deployment of the
weights. NC is satisfied by private research use.

**Train/serve consistency.** We never train on CH4Net's own imagery: their tiles are Sentinel-Hub
L1C interpolated to 10 m, whereas our scan pipeline sees GEE L1C at 20 m. Training on theirs would
deploy a distribution shift, so chips are **rebuilt through our own `fetch_chip` at 20 m** (the
identical code path used at scan time), and the CH4Net masks are regridded onto our grid. Because
all 23 sites are Turkmenistan O&G, site-held-out cross-validation controls intra-region leakage
but *not* geography — expect degraded performance on other surfaces, stated wherever the scan UI
or docs could imply generality.

### 9.2 Recovering the stripped scene metadata

Rebuilding chips at 20 m needs each tile's **date + footprint**, but the published HF release names
every tile by an opaque integer index — it carries no date, site, scene id, or georeferencing (the
preprint-era Zenodo record that did is dead). We recover that mapping self-service in
`scripts/recover_ch4net_metadata.py` (offline clustering + Earth-Engine matching, all round-trips
through `ee_call`), keyed only on the 23 published site coordinates (Vaughan et al. 2024, Table 2 —
from the CC-BY *paper*, not the gated dataset):

1. **Cluster** (offline). The 10,983 tiles fall into 7 pixel-shapes (latitude bands); within each,
   content-correlation on a plume-invariant NIR band groups tiles by ground footprint. A site's
   appearance drifts over 2017–2021 (active O&G — new pads, spoil), so clustering *over*-segments
   a site into several clusters, which is safe (no cluster spans two sites) — it just yields clean
   single-footprint cores.
2. **Geolocate** (EE). A median-composite GEE reference is built at each site coordinate; each
   reliable cluster's median tile is matched by normalised cross-correlation, and the **NCC peak
   *location*** gives the footprint centre → bbox + nearest published site. Pilots recovered centres
   a median **~10 m** from the published coordinates.
3. **Dates** (EE). Per site, one coarse chip per Sentinel-2 overpass (2017–2021); each tile is
   matched by correlation, with a hard **split-year prior** (train/val ≤ 2020, test = 2021) and a
   confidence flag.

**Results (aggregate — the per-tile mapping is a CH4Net derivative and is never committed).** All
10,983 tiles are sited across all 23 sites; the site labels are cross-validated *independently* by
the paper — recovered positives-per-site rank matches Table 2's plume percentages (the 39/38/37 %
sites get the most recovered positives; the 0 % sites almost none). Date recovery is **42 %
confident** (median correlation 0.65) at **100 % split-year consistency**, but uneven: isolated
sites are near-perfect (T18/T20/T23 ≈ 0.9 correlation) while the northern, high-activity,
low-contrast cluster (T6/T3/T7) sits near 0.45. A tile is marked **usable** under an asymmetric
policy: a **positive needs a confident date** (a wrong date rebuilds a plume-free chip under a plume
mask = label noise), whereas a **negative** only needs any plume-free scene over its footprint. This
yields **10,395 usable tiles — 409 confident positives (of 997) + all 9,986 negatives.** The reduced
positive count (and thin coverage at the northern high-emitter sites) is the main cost of working
from the metadata-stripped release, recorded as a limitation; an official index→(site, date) mapping
from the authors would supersede the recovered one.

### 9.3 Physics-informed input channels

The U-Net does not see raw reflectance. Its five input channels are built in
`openearth/methane/channels.py` — **pure NumPy, in `core`, so training and serving call the
byte-identical function** (the train/serve-consistency invariant, §9.1). The channel order *is* the
serving contract:

```
CHANNELS = ("mbmp_delta_r", "mbsp_delta_r", "ratio_b12_b11", "b12", "b11")
```

The first two are the fractional-signal fields from the retrieval (§1): the multi-band multi-pass
(MBMP, target vs. a clear reference) and single-pass (MBSP) ΔR maps. These sit **upstream of the
LUT**, so the channels are invariant to LUT recalibration (Phase 3.5) — a U-Net trained now stays
valid across LUT versions. Channels 3–5 give the network the raw SWIR context an ΔR field alone
discards: the B12/B11 band ratio and the two SWIR reflectances that carry the CH₄ absorption. Each
channel is robust-standardized `(x − median) / (1.4826·MAD)` with per-channel `median`/`MAD` frozen
into the model manifest (**data, not code** — computed once from the training chips and applied
verbatim at scan time); invalid pixels resolve to 0 after normalization. The fully convolutional
network is reflect-padded to a multiple of 32 at serve time (`pad_to_multiple`), so a scan chip need
not match the training tile size.

**One padding convention end-to-end (Phase 7).** Training previously zero-padded chips to the
fixed `INPUT_HW` while serving reflect-padded — a train/serve skew at the tile borders. `data._fit_to`
now **reflect-pads** to match `pad_to_multiple` exactly, so the network sees the same border
statistics whether a chip is padded for a training batch or for a live scan; the earlier deviation
is resolved rather than documented-around. The serve path is aligned the same way on the *reference*
axis: the ML scan draws its MBMP reference-candidate pool from the requested window **±150 days at
cloud ≤ 60 %**, the environment the training exporter used, so scan-time references have the same
temporal-baseline and cloud distribution the model was trained against (§9.5).

### 9.4 Cross-validation design and evaluation

The evaluation protocol was rebuilt in **Phase 7 (v2)** to be defensible end-to-end; the v1
numbers below are retired because their protocol was invalid. What the number means is deliberately
narrow: the model reproduces **CH4Net's MBMP-guided annotations** better than the physics baseline
does — *annotation agreement*, not independent plume detection.

**Protocol (v2, `scripts/data/ml_eval_v2.json`).**

- **Spatial grouping by site-*cluster*.** Several CH4Net "sites" are neighbouring pads in one field,
  so holding out whole *sites* still leaks ground. Sites within 5 km are single-linkage-merged into
  clusters *before* folding (measured, not hardcoded: **23 sites → 11 clusters**, 6 merged groups),
  and a hard guard **aborts** if any cross-fold chip pair overlaps > 10 % ground footprint (`0`
  violations on this data).
- **Inner-validation split (no eval-fold peeking).** Within each outer fold's train set, one cluster
  is held out as inner-val for **both** early stopping **and** prob-threshold selection. The held-out
  eval fold is touched exactly **once**, by the frozen model at the inner-val-selected threshold — so
  no operating-point or stopping decision sees the eval data.
- **Label-quality gate.** Positives whose own MBMP ΔR integrates to a **net-negative ΔΩ** (a label
  that contradicts the physics it was drawn from) are excluded — **69 / 395 (17.5 %)**. Applied to CV
  truth and the deployed refit alike.
- **Both-sides operating curves.** The model is swept over prob threshold and the physics baseline
  over `k·σ`; the headline compares the model at its inner-val threshold against the baseline at the
  pipeline default `k = 2`, with the baseline's *eval-oracle* best-`k` reported as an upper bound that
  favours it. Same scene rule and `min_px = 5` score both; pixel IoU on true positives is reported,
  not gated.

Per-fold results (primary = quality-filtered truth; frozen in `ml_eval_v2.json`):

| Fold | Held-out sites | n prim. (pos) | Inner-val thr | **Model F1** | Model P / R | Baseline k=2 F1 | Pixel IoU (TP) |
|------|----------------|---------------|---------------|-------------|-------------|-----------------|----------------|
| 0 | T1, T8, T13–T17 | 411 (101) | 0.15 | **0.631** | 0.538 / 0.762 | 0.476 | 0.351 |
| 1 | T10, T11, T20–T22 | 323 (85) | 0.95 | **0.703** | 0.725 / 0.682 | 0.428 | 0.232 |
| 2 | T2, T3, T18, T19 | 218 (47) | 0.95 | **0.528** | 0.375 / 0.894 | 0.371 | 0.278 |
| 3 | T4–T7, T9 | 201 (45) | 0.95 | **0.397** | 0.297 / 0.600 | 0.352 | 0.211 |
| 4 | T12, T23 | 173 (48) | 0.95 | **0.593** | 0.628 / 0.563 | 0.455 | 0.269 |
| **Mean** | — | — | 0.95† | **0.571** | 0.513 / 0.700 | **0.416** | — |

†deployed threshold = median of the folds' inner-val thresholds. Baseline eval-oracle best-`k`
mean F1 = 0.437 (an upper bound favouring the baseline). The model clears the gate
(**0.571 ≥ 0.416**) in the mean and in all five folds; fold 3 (T4–T7, T9) is the weakest at
0.397 vs 0.352. Four caveats bound what this means:

- **Annotation agreement, not detection (the load-bearing caveat).** CH4Net masks were drawn with
  MBMP guidance (§9.1), so they inherit MBMP's blind spots. Beating an MBMP-derived baseline on
  MBMP-derived labels makes the model a **better candidate ranker** — *not* evidence it sees plumes
  MBMP cannot. The tier feeds human review; it never auto-confirms.
- **Most labels sit below the noise floor.** Of the 326 kept-positive labels, **298 (91.4 %)** have a
  nominal Q *below* the Phase 7 global noise floor of 24.6 t/h (§7). The model is largely learning to
  reproduce annotations at emission rates the physics tier calls indistinguishable from noise — a
  hard ceiling on what "agreement" can be worth here.
- **Residual scene sharing.** Clustering removes *ground* leakage, but **256 / 617** target scenes
  still contribute chips to more than one fold (same acquisition, different pad), a declared,
  unremoved limitation recorded as `scene_sharing`.
- **Geography + deployed model.** All 23 sites are Turkmenistan O&G; cluster-held-out CV controls
  intra-region leakage, not geography (expect degradation elsewhere — the scan UI says so). The
  **deployed** model is retrained on all quality-filtered data with no early stop; its performance
  estimate is the CV aggregate above, recorded as `cv_scene_f1` with its `cv_protocol` string in the
  manifest.

**v1 (superseded).** The original evaluation (`scripts/data/ml_eval_v1.json`, mean model F1 0.597
vs baseline 0.464) is **protocol-invalid** and retained only for history: it folded by raw *site*
(neighbouring-pad ground leakage), early-stopped on the eval fold, and scored a single untuned
`threshold = 0.5` operating point. Its higher headline is an artefact of those three, not a better
model — hence v2's lower but trustworthy 0.571.

### 9.5 Serving — the ML scan and the disagreement flag

The trained network is exported to **ONNX (opset 18, dynamic H/W)** and served by the API through
**onnxruntime (CPU) only — never torch** (`packages/api` has no torch dependency; a
`test_no_ml_deps` guard enforces it, mirroring the no-UI-deps rule). The session and manifest load
lazily, so a missing model is a clean `503` at submit and the app boots with nothing installed.
Single-chip inference is ~16 ms on CPU (`latency_ms_p50` in the manifest), comfortably under the
1 s/chip budget.

`POST /methane/ml/scan {site_id, start, end, max_scenes?}` walks a site's S2 scenes: for each it
picks an MBMP reference, `fetch_chip`s target + reference, builds and normalizes the five channels,
runs the U-Net, and thresholds the probability map into candidate footprints. A scene with ≥ 1
candidate becomes a **detection row with `source="ml"`, `method="ml_unet"`, `status="candidate"`** —
it enters the *same* feed as physics detections, carrying a `score` (max candidate probability) and
a **single-pass Q**: the ΔR→ΔΩ→XCH₄ inversion and IME are run once over the ML footprint
(`ime.emission_over_mask`, no Monte-Carlo), so `q_kg_h` is magnitude-comparable in the feed while
`q_sigma_kg_h` is deliberately null — the full MC uncertainty budget stays a physics-tier feature.
Because that Q is a bare point estimate, the UI **marks it as such** (a `~` prefix, no ± band). The npz artifact carries `xch4_ppb`/`mask`/`prob`/`rgb`/`grid`, so the existing overlay
and `array.npz` routes serve ML rows unchanged.

**Physics agreement (read-derived).** Each ML row exposes `physics_agreement`, computed at feed/detail
read time from the physics rows of the same site and scene, so there is no stored column and old rows
read correctly:

- `agree`: a physics run marks some of the same ground (`plume.outlines_overlap` of the stored outlines).
- `physics_elsewhere`: it marks another place in the scene.
- `physics_no_plume`: it ran and found nothing, the genuine *ML-only* signal worth a look.
- `physics_not_run`: there is no physics row, so agreement is undetermined.

Up to ALGO 13 any physics mark on the same scene counted as `agree`. That was no evidence: a physics run
finds something in most plume-free scenes too (§8.8). The scan still snapshots the state into the result
JSON (`disagreement`) at run time for history, but the read-time field is the source of truth. In the Lab
it is a chip next to the model version and score, under the fixed caption **"ML candidate — requires
review; not an autonomous detection."**

**License / ND consequence (restated because it binds deployment).** The trained weights are a
CH4Net derivative. CC-BY-NC-ND's **ND** term forbids redistributing them, so — like the chips and
masks — **no weights, ONNX file, or manifest is ever committed** (they live under the git-ignored
`data_dir/ml/models/`); the model ships out-of-band via a settings path. The manifest records the
license and a `not_for_public_deployment` flag; any future *public* deployment of the app must ship
without these weights (retrain on a redistributable dataset) until an appropriately-licensed model
exists.

## 10. EMIT tier — independent plume evidence (Phase 6)

EMIT (the *Earth surface Mineral dust source InvesTigation* imaging spectrometer on the ISS)
retrieves methane column enhancements at **60 m** from its SWIR bands — fine enough to resolve
individual plumes and their source facilities, unlike TROPOMI's ~7 km grid. The EMIT tier attaches
EMIT's **published plume-complex product** to our detections as *independent evidence from another
instrument*; it is **not** part of our retrieval and changes no reported column or flux. Two things
make this an honest add-on rather than a second detector:

- EMIT plumes are stored as an `emit_json` blob **on the existing detection row**, never as
  detection rows of ours — so the EMIT tier writes no `detections.source` and is fully decoupled
  from the physics/ML feed. A row that was never cross-matched has `emit_json IS NULL` ("never
  checked"), distinct from a checked-but-empty result (`matches: []`).
- Every plume carries a `provenance` tag, because there are **two sources with different coverage**
  (see §10.1). No UI or number ever implies EMIT covers "now" through the frozen mirror.

### 10.1 Two sources, one plume model

`packages/core/.../methane/emit.py` exposes one `EmitPlume` model fed by two paths, split by a hard
date boundary (`gee_available` / `GEE_CH4PLM_CUTOFF = 2024-10-26`):

- **GEE V001 mirror** (`NASA/EMIT/L2B/CH4PLM`, band `methane_plume_complex`, ppm·m): a *frozen*
  copy covering 2022-08-10 → 2024-10-26; V001 was decommissioned at LP DAAC upstream. `provenance =
  "gee_v001"`, no emission rate (V001 metadata only). The outline is **not** the granule footprint —
  the band is the full matched-filter field (negatives included) cropped to a small plume tile, so
  the outline is `reduceToVectors` over the **positive-enhancement mask** `band.gt(0)` (integral, as
  `reduceToVectors` requires; `selfMask` alone leaves a float band). All outlines in a query are
  vectorised server-side and pulled in one `ee_call`.
- **LP DAAC V002 GeoJSON** (`EMITL2BCH4PLM` v002, via **earthaccess**, lazy-imported in the API so
  `create_app()` stays credential-free): the live collection past the freeze. One granule's
  `CH4PLMMETA` JSON asset (never the COG) carries the outline, max-enhancement coords, and — new in
  V002 — an **emission-rate estimate ± uncertainty** (`q_kg_h` / `q_sigma_kg_h`). The parser is
  tolerant of the DAAC/portal schema variance: missing numerics arrive as the string `"NA"` and
  coerce to `None`. `provenance = "lpdaac_v002"`. **V001 and V002 rasters are not numerically
  identical** (V002 changed the matched-filter channel selection), so a quantitative comparison
  never mixes versions.

Windows straddling the boundary query both paths and de-duplicate (same instant + near-same
location; the V002 plume wins because it carries the rate). Cross-match against a detection reuses
`validation.haversine_km`: a plume within **≤ 5 km and ≤ 3 days** of the detection's scene is a
match, sorted nearest-first (ties by smaller |Δt|), each plume located by its max-enhancement point
(V002) or outline centroid (V001).

### 10.2 Column-unit cross-check (order-of-magnitude context, **not** a gate)

EMIT reports enhancement in **ppm·m** (mixing-ratio enhancement integrated over the light path);
our retrieval reports ΔΩ in **mol/m²**. They convert through the air number density
n = P/(RT): `ΔΩ [mol/m²] = ΔE [ppm·m] × 10⁻⁶ × n`. At **US-Standard surface** (P = 101.325 kPa,
T = 288.15 K), n = 42.3 mol/m³, so **1 ppm·m ≈ 4.3 × 10⁻⁵ mol/m²** (≈ 3.7 × 10⁻⁵ at the Permian's
~900 m / 300 K, i.e. ±~15 % across plausible surface P/T — state the assumption, never treat the
constant as exact).

Applied to one live matched event — the **2023-06-16 Permian super-emitter** (CH4PLM
`…20230616T211343…`, V001), the strongest EMIT plume in that scene:

| Quantity | EMIT CH4ENH (2023-06-16, masked to plume) | Our S2 MBMP (nearest overpass 2023-06-19, +3 d) |
|---|---|---|
| masked-mean ΔΩ | 968 ppm·m ≈ **4.1 × 10⁻² mol/m²** | **1.3 mol/m²** (ΔXCH₄ₘₐₓ ≈ 9500 ppb, Q ≈ 4.1 × 10⁴ kg/h) |
| peak ΔΩ | 7506 ppm·m ≈ 0.32 mol/m² | 3.4 mol/m² |

The two **independently confirm an extreme column-scale super-emitter at this exact location**, and
the unit relationship checks out — but the magnitudes differ by ~1.5 orders. This is *expected*, not
alarming, and is why this is context and never a gate: (a) the overpasses are **3 days and two
instruments apart** — the plume, wind, and emission all differ between 2023-06-16 and 2023-06-19;
(b) the masks/thresholds differ (EMIT's positive-enhancement footprint vs our kσ plume core); and
(c) our MBMP retrieval carries the **known calibration gap** (§7, §8.2) and runs high over the
Permian's bright soil. The takeaway the docs are allowed to draw is directional only: both sensors
flag a 10⁻²–10⁰ mol/m² event here; the EMIT plume is genuine independent corroboration of the
detection, not a calibration reference.
