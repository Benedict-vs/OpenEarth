import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import type { DetectionDetail, Site } from "../api/types";
import {
  DEFAULT_ANALYSIS_KM,
  MIN_ANALYSIS_KM,
  analysisAreaPx,
  analysisAreaToBBox,
  defaultAnalysisArea,
} from "./analysisArea";
import { describeApiError } from "./apiError";
import {
  EMPTY_FEED_FILTER,
  type FeedFilter,
  detectionTags,
  isFeedFilterActive,
  matchesFeedFilter,
  nextTagMode,
  tagCounts,
} from "./feedFilter";
import {
  NOISE_FLOOR_TOOLTIP,
  detectionNumbers,
  disagreementBadge,
  formatEmission,
  formatFloorTh,
  formatRate,
  histogramOption,
  kghToTh,
  mlDetectionNumbers,
  pctFraction,
  toImageCoordinates,
  verdictBadge,
} from "./methane";
import { isIntInRange, parseNumberInput } from "./numberInput";
import { mgrsTile, referenceCheck, referenceDeltaDays } from "./referenceScene";

function siteWith(bbox: { west: number; south: number; east: number; north: number }): Site {
  return { id: 1, name: "t", bbox: { kind: "bbox", ...bbox } } as Site;
}

describe("analysis area", () => {
  it("builds a square bbox widened by 1/cos(lat)", () => {
    const box = analysisAreaToBBox({ lon: 54.2, lat: 38.5, sizeKm: 10 });
    const dLat = box.north - box.south;
    const dLon = box.east - box.west;
    expect(dLat).toBeCloseTo(10 / 111.32, 6);
    expect(dLon).toBeCloseTo(10 / (111.32 * Math.cos((38.5 * Math.PI) / 180)), 6);
    expect((box.west + box.east) / 2).toBeCloseTo(54.2, 9);
    expect((box.south + box.north) / 2).toBeCloseTo(38.5, 9);
  });

  it("stays under the 1024 px chip limit at the max size", () => {
    expect(analysisAreaPx(20)).toBeLessThanOrEqual(1024);
    expect(analysisAreaPx(10)).toBe(500);
  });

  it("defaults to a 10 km box centred on the site", () => {
    const area = defaultAnalysisArea(
      siteWith({ west: 53.7, south: 38.2, east: 54.7, north: 38.8 }),
    );
    expect(area.lon).toBeCloseTo(54.2, 9);
    expect(area.lat).toBeCloseTo(38.5, 9);
    expect(area.sizeKm).toBe(DEFAULT_ANALYSIS_KM);
  });

  it("shrinks the default to fit a small site, never below the minimum", () => {
    const small = defaultAnalysisArea(siteWith({ west: 0, south: 0, east: 0.05, north: 0.05 }));
    expect(small.sizeKm).toBeLessThan(DEFAULT_ANALYSIS_KM);
    expect(small.sizeKm).toBeGreaterThanOrEqual(MIN_ANALYSIS_KM);
  });
});

describe("toImageCoordinates", () => {
  it("passes a valid 4-corner bounds through", () => {
    const bounds = [
      [53.9, 38.5],
      [54.0, 38.5],
      [54.0, 38.4],
      [53.9, 38.4],
    ];
    expect(toImageCoordinates(bounds)).toEqual(bounds);
  });

  it("returns null for missing or malformed bounds", () => {
    expect(toImageCoordinates(null)).toBeNull();
    expect(toImageCoordinates([[1, 2]])).toBeNull();
  });
});

describe("formatEmission", () => {
  it("converts kg/h to t/h with ± σ", () => {
    expect(formatEmission(11200, 5200)).toBe("11.2 ± 5.2 t/h");
  });
  it("handles a missing σ and a missing Q", () => {
    expect(formatEmission(8000, null)).toBe("8.0 t/h");
    expect(formatEmission(null, null)).toBe("—");
  });
  it("kghToTh divides by 1000", () => {
    expect(kghToTh(2500)).toBe(2.5);
    expect(kghToTh(null)).toBeNull();
  });
});

describe("verdictBadge", () => {
  it("maps verdicts to labels + classes", () => {
    expect(verdictBadge("confirmed")).toEqual({
      label: "Confirmed",
      className: "verdict confirmed",
    });
    expect(verdictBadge("plausible").className).toContain("plausible");
    expect(verdictBadge(undefined).label).toBe("Not validated");
  });
});

describe("histogramOption", () => {
  it("builds bin centres in t/h and keeps counts", () => {
    const option = histogramOption({ edges: [0, 2000, 4000], counts: [3, 7] }) as {
      xAxis: { data: string[] };
      series: { data: number[] }[];
    };
    expect(option.xAxis.data).toEqual(["1.0", "3.0"]);
    expect(option.series[0]!.data).toEqual([3, 7]);
  });
  it("tolerates an undefined histogram", () => {
    const option = histogramOption(undefined) as { series: { data: number[] }[] };
    expect(option.series[0]!.data).toEqual([]);
  });
});

describe("detectionNumbers", () => {
  it("formats the numbers table, NaN/undefined → —", () => {
    const detail = {
      q_kg_h: 8000,
      q_sigma_kg_h: 2000,
      ime_kg: 1000,
      wind_from_deg: 270,
      xch4_max_ppb: 120,
      result: {
        l_m: 80,
        u_eff_ms: 1.77,
        u10_ms: 4,
        sigma_u10_ms: 1.5,
        calibration: { c_target: 1.02, c_ref: null },
      },
    } as unknown as DetectionDetail;
    const rows = detectionNumbers(detail);
    const byLabel = Object.fromEntries(rows.map((r) => [r.label, r.value]));
    expect(byLabel["Q (median)"]).toBe("8.0 ± 2.0 t/h");
    expect(byLabel["Plume length L"]).toBe("80 m");
    expect(byLabel["c (reference)"]).toBe("—");
  });
});

describe("mlDetectionNumbers", () => {
  it("shows single-pass Q (no ± σ) and candidate count", () => {
    const detail = {
      q_kg_h: 12000,
      q_sigma_kg_h: null,
      ime_kg: 1500,
      u10_ms: 3.2,
      wind_from_deg: 90,
      xch4_max_ppb: 200,
      result: { n_candidates: 3 },
    } as unknown as DetectionDetail;
    const byLabel = Object.fromEntries(mlDetectionNumbers(detail).map((r) => [r.label, r.value]));
    expect(byLabel["Q (single-pass)"]).toBe("~12.0 t/h"); // point estimate → tilde (fix 9a)
    expect(byLabel["Candidates"]).toBe("3");
    expect(byLabel["ΔXCH4 max"]).toBe("200 ppb");
  });
});

describe("formatEmission approx", () => {
  it("prefixes ~ only when approx is set; physics unchanged", () => {
    expect(formatEmission(4800, null, { approx: true })).toBe("~4.8 t/h");
    expect(formatEmission(4800, null)).toBe("4.8 t/h");
    expect(formatEmission(8000, 2000)).toBe("8.0 ± 2.0 t/h");
    expect(formatEmission(null, null, { approx: true })).toBe("—");
  });
});

describe("formatFloorTh", () => {
  it("formats a kg/h floor as t/h, else —", () => {
    expect(formatFloorTh(6300)).toBe("6.3 t/h");
    expect(formatFloorTh(null)).toBe("—");
    expect(formatFloorTh(undefined)).toBe("—");
  });
});

describe("pctFraction", () => {
  it("renders a 0–1 fraction as integer percent, else —", () => {
    expect(pctFraction(0.6701)).toBe("67%");
    expect(pctFraction(0)).toBe("0%");
    expect(pctFraction(null)).toBe("—");
    expect(pctFraction(undefined)).toBe("—");
    expect(pctFraction(NaN)).toBe("—");
  });
});

describe("disagreementBadge", () => {
  it("maps the read-derived agreement states, null otherwise", () => {
    expect(disagreementBadge("agree")).toEqual({
      label: "Physics marks the same spot",
      className: "disagreement agree",
    });
    expect(disagreementBadge("physics_elsewhere")).toEqual({
      label: "Physics marks another spot",
      className: "disagreement no-plume",
    });
    expect(disagreementBadge("physics_no_plume")).toEqual({
      label: "Physics found no plume",
      className: "disagreement no-plume",
    });
    expect(disagreementBadge("physics_not_run")).toEqual({
      label: "Physics not run",
      className: "disagreement not-run",
    });
    expect(disagreementBadge(undefined)).toBeNull();
    expect(disagreementBadge("nonsense")).toBeNull();
  });
});

describe("referenceCheck", () => {
  // Korpezhe 2018-06-19 with its documented pinned reference (validate_events.py).
  const TARGET = {
    scene_id: "20180619T070619_20180619T071220_T39SYC",
    time: "2018-06-19T07:12:20Z",
    cloud_pct: 0,
    relative_orbit: 106,
    spacecraft: "Sentinel-2A",
  };
  const scene = (over: Partial<typeof TARGET>) => ({ ...TARGET, ...over });

  it("accepts the documented Korpezhe reference with no warnings", () => {
    const ref = scene({
      scene_id: "20180624T070621_20180624T071359_T39SYC",
      time: "2018-06-24T07:13:59Z",
    });
    expect(referenceCheck(TARGET, ref)).toEqual({ ok: true, reason: null, warnings: [] });
    expect(referenceDeltaDays(TARGET.time, ref.time)).toBeCloseTo(5, 1);
  });

  it("refuses the target itself and a same-overpass adjacent tile", () => {
    expect(referenceCheck(TARGET, TARGET).ok).toBe(false);
    const adjacent = scene({
      scene_id: "20180619T070619_20180619T071220_T39SYD",
      time: "2018-06-19T07:12:24Z",
    });
    const check = referenceCheck(TARGET, adjacent);
    expect(check.ok).toBe(false);
    expect(check.reason).toMatch(/same overpass/i);
  });

  it("mirrors the server's ±130 d window on the target's UTC day (exclusive end)", () => {
    // Window = [2018-02-09, 2018-10-27) from target day 2018-06-19.
    expect(referenceCheck(TARGET, scene({ scene_id: "a", time: "2018-02-09T00:00:00Z" })).ok).toBe(
      true,
    );
    expect(referenceCheck(TARGET, scene({ scene_id: "b", time: "2018-02-08T23:59:59Z" })).ok).toBe(
      false,
    );
    expect(referenceCheck(TARGET, scene({ scene_id: "c", time: "2018-10-26T23:59:59Z" })).ok).toBe(
      true,
    );
    expect(referenceCheck(TARGET, scene({ scene_id: "d", time: "2018-10-27T00:00:00Z" })).ok).toBe(
      false,
    );
  });

  it("warns (but allows) different orbit, spacecraft, tile and cloudy scenes", () => {
    const check = referenceCheck(
      TARGET,
      scene({
        scene_id: "20180629T065621_20180629T070000_T40SBH",
        time: "2018-06-29T07:00:00Z",
        relative_orbit: 63,
        spacecraft: "Sentinel-2B",
        cloud_pct: 42,
      }),
    );
    expect(check.ok).toBe(true);
    expect(check.warnings).toHaveLength(4);
    expect(check.warnings.join(" ")).toMatch(/different relative orbit/);
    expect(check.warnings.join(" ")).toMatch(/different MGRS tile/);
  });

  it("says for a 2C day of a 2A image what the check showed, but not for a 2C image", () => {
    const day = (spacecraft: string) =>
      scene({ scene_id: "20180629T070619_x", time: "2018-06-29T07:00:00Z", spacecraft });
    const text = (target: string, reference: string) =>
      referenceCheck({ ...TARGET, spacecraft: target }, day(reference)).warnings.join(" ");
    expect(text("Sentinel-2A", "Sentinel-2C")).toMatch(
      /^Sentinel-2C day for a 2A or 2B image.*fewer known plumes.*never chosen/,
    );
    expect(text("Sentinel-2C", "Sentinel-2A")).toMatch(/^different spacecraft/);
    expect(text("Sentinel-2C", "Sentinel-2C")).toBe("");
  });
});

describe("mgrsTile", () => {
  it("parses the tile suffix and rejects other ids", () => {
    expect(mgrsTile("20180619T070619_20180619T071220_T39SYC")).toBe("39SYC");
    expect(mgrsTile("not-a-scene")).toBeNull();
  });
});

describe("number inputs", () => {
  it("parses blank as NaN, never 0", () => {
    expect(parseNumberInput("")).toBeNaN();
    expect(parseNumberInput("  ")).toBeNaN();
    expect(parseNumberInput("abc")).toBeNaN();
    expect(parseNumberInput("0")).toBe(0);
    expect(parseNumberInput("-103.85")).toBe(-103.85);
  });

  it("validates whole numbers in range", () => {
    expect(isIntInRange(5, 1)).toBe(true);
    expect(isIntInRange(0, 1)).toBe(false);
    expect(isIntInRange(Number.NaN, 0)).toBe(false);
    expect(isIntInRange(2.5, 0)).toBe(false);
    expect(isIntInRange(201, 1, 200)).toBe(false);
  });
});

describe("describeApiError", () => {
  it("turns a FastAPI 422 list into field: message", () => {
    const err = new ApiError(
      422,
      JSON.stringify([
        {
          type: "greater_than_equal",
          loc: ["body", "min_area_px"],
          msg: "Input should be greater than or equal to 1",
        },
      ]),
    );
    expect(describeApiError(err)).toBe("min_area_px: Input should be greater than or equal to 1");
  });

  it("passes plain details and generic errors through", () => {
    expect(describeApiError(new ApiError(409, "A site with that name already exists."))).toBe(
      "A site with that name already exists.",
    );
    expect(describeApiError(new Error("network down"))).toBe("network down");
  });
});

it("shows the source → mask distance only when a source was given", () => {
  const base = { result: {}, q_kg_h: 1000, q_sigma_kg_h: 100 } as unknown as DetectionDetail;
  expect(detectionNumbers(base).some((r) => r.label === "Source → mask")).toBe(false);
  const withSource = {
    ...base,
    result: { source_distance_m: 1412.4 },
  } as unknown as DetectionDetail;
  expect(detectionNumbers(withSource).find((r) => r.label === "Source → mask")?.value).toBe(
    "1412 m",
  );
});

it("shows the ground change only when it was measured", () => {
  const base = { result: {}, q_kg_h: 1000, q_sigma_kg_h: 100 } as unknown as DetectionDetail;
  expect(detectionNumbers(base).some((r) => r.label === "Ground change")).toBe(false);
  const changed = { ...base, result: { surface_change: 0.31 } } as unknown as DetectionDetail;
  expect(detectionNumbers(changed).find((r) => r.label === "Ground change")?.value).toMatch(/31/);
});

/** A detection at a known source, as stored since ALGO 20. */
const atSource = (q_kg_h: number | null, rate_range: DetectionDetail["rate_range"]) =>
  ({
    flags: [],
    q_kg_h,
    q_sigma_kg_h: 9100,
    rate_range,
    result: { mask_domain: "source_signal" },
  }) as unknown as DetectionDetail;
const LARGE = { p05_kg_h: 1710, p16_kg_h: 2340, p84_kg_h: 19960, p95_kg_h: 26800 };
const SMALL = { p05_kg_h: 1010, p16_kg_h: 1420, p84_kg_h: 4710, p95_kg_h: 7300 };

it("gives a rate at a known source the range that was measured for it, not the ±", () => {
  const [rate, range] = detectionNumbers(atSource(20000, LARGE));
  expect(rate).toEqual({ label: "Q (median)", value: "20.0 t/h" });
  expect(range).toMatchObject({ label: "Likely UNEP rate", value: "2.3–20 t/h" });
  expect(range?.note).toBe(
    "A rate like this one usually reads too high. If this is a plume, UNEP's rate from the same image is in this range in two of three cases, and within 1.7–27 t/h in almost nine of ten. Rates from other satellites were in it in only about half of the cases, and the others more often below it than above.",
  );
  expect(range?.hint).toMatch(/not.* the true emission/);
});

it("does not call a rate too high whose range lies around it", () => {
  const range = detectionNumbers(atSource(3000, SMALL))[1];
  expect(range?.value).toBe("1.4–4.7 t/h");
  expect(range?.note).toMatch(/^If this is a plume, UNEP's rate .* only about half of the cases/);
  // Below 20 t/h the other satellites' rates lie above it more often than below (methods §8.13).
  expect(range?.note).not.toMatch(/more often below/);
  const halfway = { ...LARGE, p16_kg_h: 5000 };
  expect(detectionNumbers(atSource(20000, halfway))[1]?.note).toMatch(/usually reads too high/);
});

it("says that the ± of an older result at a known source is too narrow", () => {
  const rows = detectionNumbers(atSource(20000, null));
  expect(rows[0]?.value).toBe("20.0 ± 9.1 t/h");
  expect(rows[0]?.note).toMatch(/± is too narrow.*Analyse the scene again/);
  expect(rows.some((r) => r.label === "Likely UNEP rate")).toBe(false);
});

it("leaves the ± alone where the source test did not measure, and where there is no rate", () => {
  const elsewhere = {
    ...atSource(20000, null),
    result: { mask_domain: "frozen_lut_delta_omega" },
  } as unknown as DetectionDetail;
  expect(detectionNumbers(elsewhere)[0]).toEqual({
    label: "Q (median)",
    value: "20.0 ± 9.1 t/h",
  });
  expect(detectionNumbers(atSource(null, null))[0]).toEqual({ label: "Q (median)", value: "—" });
});

it("shows the same range in the feed and beside UNEP's rate", () => {
  expect(formatRate(atSource(20000, LARGE))).toBe("20.0 t/h (2.3–20)");
  expect(formatRate(atSource(20000, null))).toBe("20.0 ± 9.1 t/h");
});

it("leaves out the band ratios where the rate does not rest on them", () => {
  const labels = (mask_domain: string) =>
    detectionNumbers({
      flags: [],
      result: { mask_domain, calibration: { c_target: 1.01, c_ref: 1.02 } },
    } as unknown as DetectionDetail).map((r) => r.label);
  expect(labels("frozen_lut_delta_omega")).toEqual(
    expect.arrayContaining(["c (target)", "c (reference)"]),
  );
  expect(labels("source_signal").filter((l) => l.startsWith("c ("))).toEqual([]);
});

it("says that the noise floor was measured without a source point", () => {
  expect(NOISE_FLOOR_TOOLTIP).toMatch(/when no source point is set/);
});

it("says what a plume needs to show up", () => {
  const row = (result: Record<string, unknown>) =>
    detectionNumbers({ flags: [], result } as unknown as DetectionDetail).find(
      (r) => r.label === "Visible from (simulated)",
    );
  const visible = row({ visible_q50_t_h: 5.4, visible_q90_t_h: 10.6 });
  expect(visible?.value).toBe("~5–11 t/h");
  expect(visible?.hint).toMatch(
    /not a detection limit.*with a source point found 74 of 85 above.*52 of 73 between.*30 of 68 below/,
  );
  expect(row({ visible_q50_t_h: null, visible_q90_t_h: null })).toBeUndefined();
});

it("says how many references the automatic choice rejected", () => {
  const row = (skipped: unknown[]) =>
    detectionNumbers({
      flags: [],
      result: { skipped_references: skipped },
    } as unknown as DetectionDetail).find((r) => r.label === "References rejected");
  expect(row([{ scene_id: "A" }, { scene_id: "B" }])?.value).toBe("2");
  expect(row([])).toBeUndefined();
});

describe("feed filter", () => {
  const hit = { flags: ["surface_change", "surface_correlated"], method: "mbmp" };
  const miss = { flags: ["lut_hi_clipped_mask", "source_not_in_mask"], method: "mbmp" };
  const mbsp = { flags: ["source_not_in_mask", "no_plume"], method: "mbsp" };
  const matching = (filter: FeedFilter) =>
    [hit, miss, mbsp].map((d) => matchesFeedFilter(d, filter));

  it("filters by warning, not by the detector's flags", () => {
    expect(detectionTags(hit)).toEqual(["looks_like_ground"]);
    expect(detectionTags(miss)).toEqual(["not_at_source", "looks_like_ground"]);
    expect(detectionTags(mbsp)).toEqual(["not_at_source"]);
  });

  it("counts each warning once per detection, most common first", () => {
    expect(tagCounts([hit, miss, mbsp, mbsp])).toEqual([
      ["not_at_source", 3],
      ["looks_like_ground", 2],
    ]);
  });

  it("the empty filter matches everything and is inactive", () => {
    expect(isFeedFilterActive(EMPTY_FEED_FILTER)).toBe(false);
    expect(matching(EMPTY_FEED_FILTER)).toEqual([true, true, true]);
  });

  it("require keeps only carriers; exclude drops them; both combine with AND", () => {
    expect(matching({ tags: { not_at_source: "require" }, method: "all" })).toEqual([
      false,
      true,
      true,
    ]);
    expect(matching({ tags: { not_at_source: "exclude" }, method: "all" })).toEqual([
      true,
      false,
      false,
    ]);
    const both: FeedFilter = {
      tags: { not_at_source: "require", looks_like_ground: "exclude" },
      method: "all",
    };
    expect(matching(both)).toEqual([false, false, true]);
  });

  it("filters by method", () => {
    const onlyMbsp: FeedFilter = { tags: {}, method: "mbsp" };
    expect(matching(onlyMbsp)).toEqual([false, false, true]);
    expect(isFeedFilterActive(onlyMbsp)).toBe(true);
  });

  it("a chip click cycles off → require → exclude → off", () => {
    expect(nextTagMode(undefined)).toBe("require");
    expect(nextTagMode("require")).toBe("exclude");
    expect(nextTagMode("exclude")).toBeUndefined();
  });
});
