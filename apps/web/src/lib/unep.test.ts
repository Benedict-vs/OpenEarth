import { expect, it } from "vitest";
import type { Site, UnepComparison, UnepPlume, UnepSource } from "../api/types";
import {
  comparisonRows,
  comparisonVerdict,
  noPlumeText,
  siteContains,
  siteForSource,
} from "./unep";

const SOURCE = {
  source_id: "a",
  lat: 60,
  lon: 10,
  n_plumes: 3,
  first: "2020-01-01",
  last: "2024-03-01",
  last_sentinel2: "2024-02-15",
  q_median_kg_h: 4000,
} as UnepSource;

const plume = (inside: number | null): UnepPlume =>
  ({
    q_kg_h: 6500,
    q_sigma_kg_h: 1500,
    mask_in_outline: inside,
    outline_covered: inside == null ? null : 0.11,
  }) as UnepPlume;

it("opens a site around the source and its last Sentinel-2 plume", () => {
  const site = siteForSource(SOURCE);
  expect(site.name).toBe("UNEP source 60.0000, 10.0000");
  expect(siteContains(site as Site, 60, 10)).toBe(true);
  expect(siteContains(site as Site, 60.2, 10)).toBe(false);
  // cos 60° = 0.5: twice as many degrees of longitude for the same distance.
  const { west, east, south, north } = site.bbox;
  expect((east - west) / (north - south)).toBeCloseTo(2);
  expect([site.date_hint_start, site.date_hint_end]).toEqual(["2024-01-01", "2024-03-31"]);
});

it("leaves the period open for a source only Landsat has seen", () => {
  expect(siteForSource({ ...SOURCE, last_sentinel2: null })).not.toHaveProperty("date_hint_start");
});

it("sets our numbers beside UNEP's and says when they are not the same object", () => {
  const ours = { q_kg_h: 5200, q_sigma_kg_h: 2000, rate_range: null };
  expect(comparisonRows(plume(0.8), ours).map((r) => r.value)).toEqual([
    "6.5 ± 1.5 t/h",
    "5.2 ± 2.0 t/h",
    "80 %",
    "11 %",
  ]);
  const rate_range = { p05_kg_h: 1400, p16_kg_h: 2200, p84_kg_h: 6900, p95_kg_h: 9900 };
  const ranged = comparisonRows(plume(0.8), { ...ours, rate_range })[1];
  expect(ranged?.value).toBe("5.2 t/h (2.2–6.9)");
  expect(ranged?.hint).toMatch(/^in brackets: where UNEP's rate .* other satellites .* about half/);
  // Without brackets there is nothing to explain.
  expect(comparisonRows(plume(0.8), ours)[1]?.hint).toBeUndefined();
  expect(comparisonRows(plume(null), { ...ours, rate_range })[1]?.hint).toBeUndefined();
  expect(comparisonVerdict(plume(0.8))).toMatch(/overlaps/);
  expect(comparisonVerdict(plume(0))).toMatch(/not about the same object/);
  expect(comparisonRows(plume(null), ours).map((r) => r.value)).toEqual(["6.5 ± 1.5 t/h", "none"]);
  expect(comparisonVerdict(plume(null))).toMatch(/we found none/);
});

it("never reads a missing entry as plume-free", () => {
  const empty = { plumes: [], table_end: "2024-12-30", attribution: "" } as UnepComparison;
  expect(noPlumeText(empty, "2024-07-20T07:16:31Z")).toMatch(
    /does not mean there was none.*whether UNEP looked/,
  );
  expect(noPlumeText(empty, "2025-02-01T07:16:31Z")).toMatch(/newer than UNEP's table/);
});
