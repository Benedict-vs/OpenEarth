/** Pure helpers for the Methane Lab (no React, no map — unit-tested). */
import type { EChartsCoreOption } from "echarts/core";
import { ApiError } from "../api/client";
import type { BBoxIn, Detection, DetectionDetail, MethaneHistogram, Site } from "../api/types";

/**
 * The analysis area sent as the analyze/ML-scan `roi`: a square box centred on
 * (lon, lat). Site ROIs are browse-scale (~100 km) and exceed the 20 m chip
 * limit, so analysis always runs on a chip-sized sub-area of the site.
 */
export interface AnalysisArea {
  lon: number;
  lat: number;
  sizeKm: number;
}

export const KM_PER_DEG = 111.32;

/** The server refuses chips over 1024 px; at 20 m that is ~20.5 km per side. */
export const MAX_ANALYSIS_KM = 20;
export const MIN_ANALYSIS_KM = 2;
export const DEFAULT_ANALYSIS_KM = 10;

/** Chip side length in 20 m pixels for a given box size. */
export function analysisAreaPx(sizeKm: number): number {
  return Math.ceil((sizeKm * 1000) / 20);
}

/** The square analysis bbox around the area's centre (lon widened by 1/cos φ). */
export function analysisAreaToBBox(area: AnalysisArea): BBoxIn {
  const halfLat = area.sizeKm / KM_PER_DEG / 2;
  // Clamp cos φ away from 0 so polar centres cannot blow up the width.
  const cosLat = Math.max(Math.cos((area.lat * Math.PI) / 180), 0.01);
  const halfLon = area.sizeKm / (KM_PER_DEG * cosLat) / 2;
  return {
    kind: "bbox",
    west: area.lon - halfLon,
    south: area.lat - halfLat,
    east: area.lon + halfLon,
    north: area.lat + halfLat,
  };
}

/** True when (lat, lon) lies inside the analysis square — a source outside it is
 *  ignored by the retrieval (flag ``source_outside_chip``). */
export function isInAnalysisArea(area: AnalysisArea, lat: number, lon: number): boolean {
  const b = analysisAreaToBBox(area);
  return lon >= b.west && lon <= b.east && lat >= b.south && lat <= b.north;
}

/** A finite latitude/longitude pair within range (typed coordinates). */
export function isValidLatLon(lat: number, lon: number): boolean {
  return (
    Number.isFinite(lat) &&
    Number.isFinite(lon) &&
    lat >= -90 &&
    lat <= 90 &&
    lon >= -180 &&
    lon <= 180
  );
}

/** Default analysis area for a site: centred, 10 km (shrunk to fit small sites). */
export function defaultAnalysisArea(site: Site): AnalysisArea {
  const { west, south, east, north } = site.bbox;
  const lon = (west + east) / 2;
  const lat = (south + north) / 2;
  const cosLat = Math.max(Math.cos((lat * Math.PI) / 180), 0.01);
  const widthKm = (east - west) * KM_PER_DEG * cosLat;
  const heightKm = (north - south) * KM_PER_DEG;
  const fitKm = Math.min(DEFAULT_ANALYSIS_KM, widthKm, heightKm);
  return { lon, lat, sizeKm: Math.max(MIN_ANALYSIS_KM, Math.round(fitKm)) };
}

/**
 * Pinned-MBMP-reference rules, mirroring the server: `detect.analyze` resolves
 * an explicit reference only among scenes listed within ±130 d of the target's
 * UTC day (exclusive end), and `pick_reference`'s 1-day floor excludes a
 * same-overpass scene — an adjacent tile of the same acquisition images the
 * same plume, so differencing against it would cancel the signal.
 */
export const REFERENCE_WINDOW_DAYS = 130;
export const REFERENCE_MIN_DAYS = 1;
/** The scene table's ● threshold — the auto picker's `max_cloud`. */
export const REFERENCE_CLEAR_PCT = 30;

const DAY_MS = 86_400_000;

/** The scene fields the reference rules need (a subset of `SceneOut`). */
export interface ReferenceSceneInfo {
  scene_id: string;
  time: string;
  cloud_pct: number;
  relative_orbit: number;
  spacecraft: string;
}

export interface ReferenceCheck {
  /** False ⇒ the server would refuse it, or it would cancel the plume. */
  ok: boolean;
  reason: string | null;
  /** Usable, but the run will carry a QC flag or deserves a look. */
  warnings: string[];
}

/** Signed reference − target offset in days. */
export function referenceDeltaDays(targetTime: string, referenceTime: string): number {
  return (Date.parse(referenceTime) - Date.parse(targetTime)) / DAY_MS;
}

/** MGRS tile from an S2 product id (`…_T39SYC`), or null. Near UTM-zone edges
 *  one acquisition is listed once per overlapping tile — this tells them apart. */
export function mgrsTile(sceneId: string): string | null {
  return /_T(\d{2}[A-Z]{3})$/.exec(sceneId)?.[1] ?? null;
}

export function referenceCheck(
  target: ReferenceSceneInfo,
  candidate: ReferenceSceneInfo,
): ReferenceCheck {
  const refuse = (reason: string): ReferenceCheck => ({ ok: false, reason, warnings: [] });
  if (candidate.scene_id === target.scene_id) return refuse("This is the target scene.");

  const delta = referenceDeltaDays(target.time, candidate.time);
  if (Math.abs(delta) < REFERENCE_MIN_DAYS) {
    return refuse(
      "Same overpass as the target — it images the same plume, so differencing would cancel it.",
    );
  }
  const targetDay = Date.parse(`${target.time.slice(0, 10)}T00:00:00Z`);
  const candidateMs = Date.parse(candidate.time);
  if (
    candidateMs < targetDay - REFERENCE_WINDOW_DAYS * DAY_MS ||
    candidateMs >= targetDay + REFERENCE_WINDOW_DAYS * DAY_MS
  ) {
    return refuse(
      `More than ${REFERENCE_WINDOW_DAYS} days from the target — outside the server's reference search window.`,
    );
  }

  const warnings: string[] = [];
  if (candidate.relative_orbit !== target.relative_orbit) {
    warnings.push(
      `different relative orbit (${candidate.relative_orbit} vs ${target.relative_orbit}) — viewing geometry differs; flagged different_orbit_reference`,
    );
  }
  if (candidate.spacecraft !== target.spacecraft) {
    warnings.push(
      "different spacecraft — S2A/S2B/S2C SWIR responses differ slightly; the auto picker avoids this",
    );
  }
  const [tTile, cTile] = [mgrsTile(target.scene_id), mgrsTile(candidate.scene_id)];
  if (tTile && cTile && tTile !== cTile) {
    warnings.push(`different MGRS tile (${cTile} vs ${tTile}); flagged cross_tile_reference`);
  }
  if (candidate.cloud_pct > REFERENCE_CLEAR_PCT) {
    warnings.push(
      `${candidate.cloud_pct.toFixed(0)}% tile cloud (> ${REFERENCE_CLEAR_PCT}%) — check the chip is clear in the RGB`,
    );
  }
  return { ok: true, reason: null, warnings };
}

/** MapLibre image-source corner order [TL, TR, BR, BL]. */
export type ImageCoordinates = [
  [number, number],
  [number, number],
  [number, number],
  [number, number],
];

/**
 * The API's `overlay_bounds` (`[[w,n],[e,n],[e,s],[w,s]]`) is already in
 * MapLibre image-source order; validate the shape and coerce the tuple type.
 */
export function toImageCoordinates(bounds: number[][] | null | undefined): ImageCoordinates | null {
  if (!bounds || bounds.length !== 4) return null;
  return bounds.map(([lon, lat]) => [lon, lat]) as ImageCoordinates;
}

/** kg/h → tonnes/hour, the display unit for emission rates. */
export function kghToTh(value: number | null | undefined): number | null {
  return value == null ? null : value / 1000;
}

/** Caption for the ML single-pass Q — it carries strictly less information than
 * the physics Q ± σ next to it, so it must not read as a comparable number. */
export const ML_Q_CAPTION =
  "single-pass point estimate over the ML footprint — no uncertainty budget";

/** Format an emission rate ± σ as "Q ± σ t/h" (or "—" when absent).
 * ``approx`` marks a point estimate (ML single-pass Q) with a leading "~". */
export function formatEmission(
  qKgh: number | null,
  sigmaKgh: number | null,
  opts?: { approx?: boolean },
): string {
  const q = kghToTh(qKgh);
  if (q == null) return "—";
  const s = kghToTh(sigmaKgh);
  const body = s == null ? q.toFixed(1) : `${q.toFixed(1)} ± ${s.toFixed(1)}`;
  return `${opts?.approx ? "~" : ""}${body} t/h`;
}

export interface VerdictBadge {
  label: string;
  className: string;
}

/** Map a validation verdict to a display label + CSS modifier class. */
export function verdictBadge(verdict: string | null | undefined): VerdictBadge {
  switch (verdict) {
    case "confirmed":
      return { label: "Confirmed", className: "verdict confirmed" };
    case "plausible":
      return { label: "Plausible", className: "verdict plausible" };
    case "contradicted":
      return { label: "Contradicted", className: "verdict contradicted" };
    case "unvalidated":
      return { label: "Unvalidated", className: "verdict unvalidated" };
    default:
      return { label: "Not validated", className: "verdict none" };
  }
}

/** Build an ECharts bar option for the Monte-Carlo Q histogram (edges in kg/h). */
export function histogramOption(histogram: MethaneHistogram | undefined): EChartsCoreOption {
  const edges = histogram?.edges ?? [];
  const counts = histogram?.counts ?? [];
  // Bin centre (t/h) for each of the N-1 bars.
  const centers = counts.map((_c, i) =>
    (((edges[i] ?? 0) + (edges[i + 1] ?? 0)) / 2 / 1000).toFixed(1),
  );
  return {
    grid: { left: 44, right: 12, top: 12, bottom: 28 },
    xAxis: {
      type: "category",
      data: centers,
      name: "Q (t/h)",
      nameLocation: "middle",
      nameGap: 22,
      axisLabel: { fontSize: 10 },
    },
    yAxis: { type: "value", name: "draws", axisLabel: { fontSize: 10 } },
    tooltip: { trigger: "axis" },
    series: [{ type: "bar", data: counts, itemStyle: { color: "#d9534f" }, barCategoryGap: "10%" }],
  };
}

/** The rows of the detection "numbers" table, formatted for display. */
export interface NumberRow {
  label: string;
  value: string;
  /** Tooltip on the label, for a row that is easy to misread. */
  hint?: string;
}

function fmt(value: unknown, digits = 2, unit = ""): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `${value.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

/** What a plume at the source needs to show up in this scene: only for MBMP with a source,
 * and shown without a plume too, since that is when the question comes up. */
export function visibleFromRows(detail: DetectionDetail): NumberRow[] {
  const r = (detail.result ?? {}) as Record<string, unknown>;
  if (typeof r.visible_q50_t_h !== "number" || typeof r.visible_q90_t_h !== "number") return [];
  return [
    {
      label: "Visible from (simulated)",
      value: `~${fmt(r.visible_q50_t_h, 0)}–${fmt(r.visible_q90_t_h, 0)} t/h`,
      hint: VISIBLE_FROM_TOOLTIP,
    },
  ];
}

export function detectionNumbers(detail: DetectionDetail): NumberRow[] {
  const r = (detail.result ?? {}) as Record<string, unknown>;
  const calib = (r.calibration ?? {}) as Record<string, unknown>;
  return [
    { label: "Q (median)", value: formatEmission(detail.q_kg_h, detail.q_sigma_kg_h) },
    { label: "IME", value: fmt(detail.ime_kg, 1, "kg") },
    { label: "Plume length L", value: fmt(r.l_m, 0, "m") },
    { label: "U_eff", value: fmt(r.u_eff_ms, 2, "m/s") },
    { label: "U10 ± σ", value: `${fmt(r.u10_ms, 1)} ± ${fmt(r.sigma_u10_ms, 1)} m/s` },
    { label: "Wind from", value: fmt(detail.wind_from_deg, 0, "°") },
    { label: "ΔXCH4 max", value: fmt(detail.xch4_max_ppb, 0, "ppb") },
    { label: "c (target)", value: fmt(calib.c_target, 4) },
    { label: "c (reference)", value: fmt(calib.c_ref, 4) },
    // Only when a source point was given: how far the reported mask is from it.
    ...(typeof r.source_distance_m === "number"
      ? [{ label: "Source → mask", value: fmt(r.source_distance_m, 0, "m") }]
      : []),
    ...visibleFromRows(detail),
    // Only for MBMP with a plume: the B8A/B11 change under the mask against the reference.
    ...(typeof r.surface_change === "number"
      ? [{ label: "Ground change", value: fmt(r.surface_change * 100, 0, "%") }]
      : []),
    // Only when the automatic choice passed over better-ranked references.
    ...(Array.isArray(r.skipped_references) && r.skipped_references.length > 0
      ? [{ label: "References rejected", value: fmt(r.skipped_references.length, 0) }]
      : []),
  ];
}

/** Numbers for an ML candidate: single-pass Q (no Monte-Carlo σ) + footprint stats. */
export function mlDetectionNumbers(detail: DetectionDetail): NumberRow[] {
  const r = (detail.result ?? {}) as Record<string, unknown>;
  return [
    {
      label: "Q (single-pass)",
      value: formatEmission(detail.q_kg_h, detail.q_sigma_kg_h, { approx: true }),
    },
    { label: "IME", value: fmt(detail.ime_kg, 1, "kg") },
    { label: "U10", value: fmt(detail.u10_ms, 1, "m/s") },
    { label: "Wind from", value: fmt(detail.wind_from_deg, 0, "°") },
    { label: "ΔXCH4 max", value: fmt(detail.xch4_max_ppb, 0, "ppb") },
    { label: "Candidates", value: fmt(r.n_candidates, 0) },
  ];
}

/** What the "Visible from (simulated)" row means, and what it does not. */
export const VISIBLE_FROM_TOOLTIP =
  "a rough guide, not a detection limit: at the lower rate half, at the upper rate nine in ten simulated plumes from this source would pass the plume-shape test in this scene. Real plumes do worse: of UNEP's strong plumes on fresh scenes the test found 23 of 28 above the upper rate, and still 3 of 27 below the lower one. So finding nothing does not prove that the source emits less";

/** Tooltip for the empirical-noise-floor context (fix 1 + fix 9b). */
export const NOISE_FLOOR_TOOLTIP =
  "at or below the median Q this pipeline retrieves from plume-free scene pairs at this site — indistinguishable from retrieval noise";

/** Format a floor Q (kg/h) as "6.3 t/h", or "—". */
export function formatFloorTh(kgh: number | null | undefined): string {
  const t = kghToTh(kgh);
  return t == null ? "—" : `${t.toFixed(1)} t/h`;
}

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

/** A tag filter's per-tag mode: "require" shows only cards carrying the tag, "exclude" hides them. */
export type TagFilterMode = "require" | "exclude";

export interface FeedFilter {
  tags: Record<string, TagFilterMode>;
  method: "all" | "mbmp" | "mbsp";
}

export const EMPTY_FEED_FILTER: FeedFilter = { tags: {}, method: "all" };

/** Pseudo-tag for the read-derived `below_noise_floor` field (it is not a detector flag). */
export const BELOW_FLOOR_TAG = "below_noise_floor";

/** The filterable tags of one detection: its QC flags plus the below-noise-floor context. */
export function detectionTags(d: Pick<Detection, "flags" | "below_noise_floor">): string[] {
  return d.below_noise_floor ? [...d.flags, BELOW_FLOOR_TAG] : d.flags;
}

/** Tag → number of detections carrying it, most common first (ties alphabetical). */
export function tagCounts(
  detections: readonly Pick<Detection, "flags" | "below_noise_floor">[],
): [string, number][] {
  const counts = new Map<string, number>();
  for (const d of detections) {
    for (const tag of new Set(detectionTags(d))) counts.set(tag, (counts.get(tag) ?? 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/** Every required tag present, no excluded tag present, and the method matches. */
export function matchesFeedFilter(
  d: Pick<Detection, "flags" | "below_noise_floor" | "method">,
  filter: FeedFilter,
): boolean {
  if (filter.method !== "all" && d.method !== filter.method) return false;
  const tags = new Set(detectionTags(d));
  for (const [tag, mode] of Object.entries(filter.tags)) {
    if (mode === "require" && !tags.has(tag)) return false;
    if (mode === "exclude" && tags.has(tag)) return false;
  }
  return true;
}

/** One click on a tag chip: off → show only → hide → off. */
export function nextTagMode(mode: TagFilterMode | undefined): TagFilterMode | undefined {
  if (mode === undefined) return "require";
  if (mode === "require") return "exclude";
  return undefined;
}

export function isFeedFilterActive(filter: FeedFilter): boolean {
  return filter.method !== "all" || Object.keys(filter.tags).length > 0;
}

/** Format a 0–1 fraction as a integer percent, or "—". */
export function pctFraction(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value * 100)}%` : "—";
}

/** Map the read-derived ML↔physics agreement state (fix 8) to a badge.
 * ``agree`` means a physics run found an actual plume on the same scene — not
 * merely that a physics row exists (a no-plume run writes a row too). */
export function disagreementBadge(state: string | null | undefined): VerdictBadge | null {
  switch (state) {
    case "agree":
      return { label: "Physics agrees (plume found)", className: "disagreement agree" };
    case "physics_no_plume":
      return { label: "Physics found no plume", className: "disagreement no-plume" };
    case "physics_not_run":
      return { label: "Physics not run", className: "disagreement not-run" };
    default:
      return null;
  }
}

/**
 * One readable line from a failed API call. FastAPI 422s carry a JSON list of
 * pydantic errors; show "field: message" instead of the raw blob.
 */
export function describeApiError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 422) {
      try {
        const items = JSON.parse(err.detail) as { loc?: unknown[]; msg?: string }[];
        if (Array.isArray(items) && items.length > 0) {
          return items
            .map((it) => {
              const field = (it.loc ?? []).filter((p) => p !== "body").join(".");
              return field ? `${field}: ${it.msg ?? "invalid"}` : (it.msg ?? "invalid");
            })
            .join("; ");
        }
      } catch {
        // detail was a plain string — fall through
      }
    }
    return err.detail || `Request failed (${err.status})`;
  }
  return err instanceof Error ? err.message : "Request failed";
}

/**
 * Parse a numeric text input strictly: blank or non-numeric is NaN, never 0
 * (`Number("")` is 0 — a blank "east" used to save a site at 0°).
 */
export function parseNumberInput(text: string): number {
  return text.trim() === "" ? Number.NaN : Number(text);
}

/** An integer within [min, max] (inclusive), for run-parameter validation. */
export function isIntInRange(value: number, min: number, max = Number.POSITIVE_INFINITY): boolean {
  return Number.isInteger(value) && value >= min && value <= max;
}
