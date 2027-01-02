/** How the Methane Lab words and formats a detection (no React, no map — unit-tested). */
import type { EChartsCoreOption } from "echarts/core";
import type { DetectionDetail, MethaneHistogram } from "../api/types";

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

/** What a row of the feed and the detail view both hold about a rate. */
type Rate = Pick<DetectionDetail, "q_kg_h" | "q_sigma_kg_h" | "rate_range">;

/** Two ends in t/h with two significant digits: more would claim a precision the range lacks. */
function formatRange(lowKgh: number, highKgh: number): string {
  const round = (kgh: number) => Number((kgh / 1000).toPrecision(2));
  return `${round(lowKgh)}–${round(highKgh)}`;
}

export const RATE_RANGE_CAPTION =
  "in brackets: where UNEP's rate for the same image likely lies, if this is a plume. Rates from other satellites lie in it in only about half of the cases";

/** Our rate in one line, with the range measured for a rate at a known source, else with its ±. */
export function formatRate(rate: Rate): string {
  const { q_kg_h, q_sigma_kg_h, rate_range: range } = rate;
  if (!range) return formatEmission(q_kg_h, q_sigma_kg_h);
  return `${formatEmission(q_kg_h, null)} (${formatRange(range.p16_kg_h, range.p84_kg_h)})`;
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
  /** Shown under the row: what a reader must not miss. */
  note?: string;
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
    ...rateRows(detail),
    { label: "IME", value: fmt(detail.ime_kg, 1, "kg") },
    { label: "Plume length L", value: fmt(r.l_m, 0, "m") },
    { label: "U_eff", value: fmt(r.u_eff_ms, 2, "m/s") },
    { label: "U10 ± σ", value: `${fmt(r.u10_ms, 1)} ± ${fmt(r.sigma_u10_ms, 1)} m/s` },
    { label: "Wind from", value: fmt(detail.wind_from_deg, 0, "°") },
    { label: "ΔXCH4 max", value: fmt(detail.xch4_max_ppb, 0, "ppb") },
    // The band ratio of each image. At a known source the rate does not rest on them.
    ...(measuredAtSource(detail)
      ? []
      : [
          { label: "c (target)", value: fmt(calib.c_target, 4) },
          { label: "c (reference)", value: fmt(calib.c_ref, 4) },
        ]),
    // Only when a source point was given: how far the reported mask is from it.
    ...(typeof r.source_distance_m === "number"
      ? [{ label: "Source → mask", value: fmt(r.source_distance_m, 0, "m") }]
      : []),
    ...visibleFromRows(detail),
    // Only for MBMP with a plume: the B8A/B11 change under the mask against the reference.
    ...(typeof r.surface_change === "number"
      ? [{ label: "Ground change", value: fmt(r.surface_change * 100, 0, "%") }]
      : []),
    // Only when the automatic choice looked at references and rejected them.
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

/** The source test drew the outline and gave the rate, not the mask rule. */
function measuredAtSource(detail: DetectionDetail): boolean {
  return (detail.result as Record<string, unknown> | null)?.mask_domain === "source_signal";
}

/** The rate, and at a known source the range it was measured to have (docs/methane_methods.md
 * §8.13) in place of the ±, which is too narrow there. */
function rateRows(detail: DetectionDetail): NumberRow[] {
  const label = "Q (median)";
  const { q_kg_h: q, rate_range: range } = detail;
  if (q != null && range) {
    return [
      { label, value: formatEmission(q, null) },
      {
        label: "Likely UNEP rate",
        value: `${formatRange(range.p16_kg_h, range.p84_kg_h)} t/h`,
        hint: RATE_RANGE_TOOLTIP,
        note: rateRangeNote(q, range),
      },
    ];
  }
  const value = formatEmission(q, detail.q_sigma_kg_h);
  return [
    q != null && measuredAtSource(detail)
      ? { label, value, note: NO_RANGE_NOTE }
      : { label, value },
  ];
}

/** What the range is measured against, and that other satellites agree with it less often. */
function rateRangeNote(q: number, range: NonNullable<Rate["rate_range"]>): string {
  // Most of the range lies below the rate itself, which a reader would not expect.
  const high = Math.sqrt(range.p16_kg_h * range.p84_kg_h) < 0.7 * q;
  const lead = high ? "A rate like this one usually reads too high. " : "";
  const wider = formatRange(range.p05_kg_h, range.p95_kg_h);
  const others =
    q >= 20_000
      ? "and the others more often below it than above"
      : "so the true rate is less certain";
  return `${lead}If this is a plume, UNEP's rate from the same image is in this range in two of three cases, and within ${wider} t/h in almost nine of ten. Rates from other satellites were in it in only about half of the cases, ${others}.`;
}

const NO_RANGE_NOTE =
  "The ± is too narrow for a rate at a known source, above all for a large one. Analyse the scene again to get a range that fits.";

const RATE_RANGE_TOOLTIP =
  "where UNEP's rate for the same image lies, given our rate and how dark the mark is. In a test on 258 other plumes it held 65%, and the wider one 85%; the ± held 55%. Of 51 rates from another satellite within the hour it held 53% and 82%. It is not an interval around the true emission, because UNEP's rate is an estimate from the same picture. It was made on oil and gas sites: for landfills, coal mines and sources at sea it is hardly tested";

/** What the "Visible from (simulated)" row means, and what it does not. */
const VISIBLE_FROM_TOOLTIP =
  "a rough guide, not a detection limit: at the lower rate half, at the upper rate nine in ten simulated plumes from this source would pass the plume-shape test in this scene. Real plumes are harder: of UNEP's plumes of 2 t/h or more on fresh images, the Lab with a source point found 74 of 85 above the upper rate, 52 of 73 between the two and 30 of 68 below the lower one. So finding nothing does not prove that the source emits less";

/** Tooltip for the empirical-noise-floor context (fix 1 + fix 9b). */
export const NOISE_FLOOR_TOOLTIP =
  "the median rate this method reports on plume-free scenes from this site (or from all sites) when no source point is set. Context only, not a test of a result: many real plumes that we find lie below it too";

/** Format a floor Q (kg/h) as "6.3 t/h", or "—". */
export function formatFloorTh(kgh: number | null | undefined): string {
  const t = kghToTh(kgh);
  return t == null ? "—" : `${t.toFixed(1)} t/h`;
}

/** Format a 0–1 fraction as a integer percent, or "—". */
export function pctFraction(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value * 100)}%` : "—";
}

/** Map the read-derived ML↔physics agreement state to a badge. ``agree`` means that a
 * physics run marks some of the same ground, not only that it found something that day. */
export function disagreementBadge(state: string | null | undefined): VerdictBadge | null {
  switch (state) {
    case "agree":
      return { label: "Physics marks the same spot", className: "disagreement agree" };
    case "physics_elsewhere":
      return { label: "Physics marks another spot", className: "disagreement no-plume" };
    case "physics_no_plume":
      return { label: "Physics found no plume", className: "disagreement no-plume" };
    case "physics_not_run":
      return { label: "Physics not run", className: "disagreement not-run" };
    default:
      return null;
  }
}
