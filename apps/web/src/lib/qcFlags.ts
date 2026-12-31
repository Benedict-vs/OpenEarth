/** Human-readable hints for the detector's QC flags (Phase 7 diagnostics). */
export const FLAG_HINTS: Record<string, string> = {
  cross_tile_reference:
    "reference from a different UTM tile — registration/BRDF structure inflates noise; prefer a same-tile reference",
  possible_reference_contamination:
    "the reference scene itself shows an enhancement at the source (or, without a source point, at the reported plume) — a recurrent emitter may have no plume-free reference; consider MBSP or pin a different date",
  unstable_mask:
    "the plume mask swings by ≥4× across the k-sweep (or a k empties it) — the rate is mask-noise-dominated, order-of-magnitude only",
  lut_hi_clipped_mask:
    "much of the masked plume hit the top of the inversion range — the reported column and rate are biased low",
  different_orbit_reference:
    "reference from a different orbit — larger view-angle/BRDF difference than a same-orbit pair",
  nan_in_mask: "some masked pixels have no retrieval (NaN); they contribute zero to the IME",
  wind_fallback_used: "ERA5-Land had no cell here; global ERA5 10 m wind was used",
  composite_reference_unavailable:
    "too few same-orbit scenes for a composite reference — fell back to a single reference",
  composite_amf_spread:
    "the composite's members span a wide solar/viewing geometry — the median-AMF ref-pass inversion is a coarse approximation here",
  flare_lit_target:
    "a lit gas flare (NHI hot pixel) in the target scene — its SWIR thermal signal corrupts the B11/B12 retrieval; the hot pixels are excluded from the calibration and NaN-ed before inversion",
  flare_lit_reference:
    "a lit flare in the reference scene — a lit→unlit transition between scenes can mimic a plume at the stack; the hot pixels are excluded",
  not_b12_dimming:
    "the in-mask mean B12 signal is not dimming (target ΔR ≥ 0) — a real methane plume absorbs in B12, so this component may be a surface or reference artifact",
  surface_correlated:
    "the plume mask correlates with the visible (B4/B3/B2) bands — methane is invisible there, so the mask may be tracking a surface feature, not gas",
  sparse_chip: "fewer than 70% of the chip's pixels are valid — the retrieval is unreliable here",
  net_negative_ime:
    "the ML footprint's integrated ΔΩ is net negative — a column deficit, not an enhancement; the Q is reported as computed but this is unlikely to be a plume",
  source_not_in_mask:
    "a source point was given but the reported mask does not touch it (±60 m) — it is the chip's strongest blob instead. 'Source → mask' says how far off: a few hundred m may still be this plume (coordinate error, fragmented mask); kilometres means the Q is not this source's rate",
  source_linked_mask:
    "nothing solid sits at the source itself; this mask is joined to it only by a thin trail of pixels above the threshold, so it can start a few hundred metres away. In tests with injected plumes about half of such links were chance: check the overlay before trusting the rate",
  surface_change:
    "the ground under the mask changed brightness by more than 10 % against the reference scene, in bands methane barely affects (soot, a burn scar, water, construction). MBMP reads that as methane, so the rate can be far too high; pin a reference from after the change",
  incomplete_reference:
    "the reference scene has data for less than 95% of the area (or of the 2 km around the source): it is cut off by its tile or swath edge, and nothing can be detected in the missing part. Pin a reference that covers it",
  possible_plume:
    "possible plume, unconfirmed: the mask rule finds nothing at the source, but the area downwind of it looks more like a plume than most places in this scene. A reason to look closer, not evidence. No rate is given for it; a Q shown here belongs to another object. On fresh scenes with a 5 km area it came up on 15 of 118 days with a strong plume (5 t/h or more) and on 5 of 125 days without one, but at about half of the sources it made no difference. With a 10 km area it was 15 of 118 and 13 of 125, so there it says almost nothing: a 5 km area is the better try. No hint does not mean no plume",
  blind_ground:
    'more than 20% of the ground (within 1 km of the source, if one is set) is too bright for the conversion to methane on both days, so the map is exactly zero there, or there is no usable data at all. A plume over it is weakened or vanishes: "no plume" is not an answer here, and a rate can be too low',
  reference_mismatch:
    "more than 12% of the area (or of the 2 km around the source) looks different in the reference and the target: cloud, cloud shadow, snow or flooding in one of them, which MBMP can read as methane. Pin a clearer reference; if the target itself is cloudy, no reference helps",
  source_outside_chip:
    "the source point lies outside the analysis area and was ignored — centre the area on the source",
  no_reference_mbsp_fallback:
    "MBMP was requested but no reference qualified (≤ 30 % cloud, 1–120 d) — this is a single-scene MBSP result; pin a reference to run MBMP",
  cloudy_chip: "high mean blue-band (B2) reflectance suggests cloud/haze contamination",
};
