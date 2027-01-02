import { describe, expect, it } from "vitest";
import type { DetectionDetail } from "../api/types";
import { labNotes, labWarnings, warningInfo } from "./warnings";

const labels = (...flags: string[]) => labWarnings(flags).map((w) => w.label);
const notes = (flags: string[], result: Record<string, unknown> = {}, run = {}) =>
  labNotes({ flags, result, source: "physics", method: "mbmp", ...run } as DetectionDetail);

describe("warnings", () => {
  it("gives every flag of the detector its plain name", () => {
    expect(labels("source_not_in_mask")).toEqual(["Not at your source"]);
    expect(labels("reference_mismatch")).toEqual(["Comparison image unusable"]);
    expect(labels("incomplete_reference")).toEqual(["Comparison image unusable"]);
    expect(labels("net_negative_ime")).toEqual(["ML footprint is negative"]);
    for (const flag of [
      "surface_change",
      "surface_correlated",
      "lut_hi_clipped_mask",
      "possible_reference_contamination",
    ])
      expect(labels(flag)).toEqual(["Looks like ground, not gas"]);
  });

  it("shows flags with one meaning as one warning that gives every reason", () => {
    const warnings = labWarnings(["surface_correlated", "no_plume", "surface_change"]);
    expect(warnings).toHaveLength(1);
    expect(warnings[0]?.text).toMatch(
      /changed brightness.*visible light.*mistake ground for methane/,
    );
    expect(warnings[0]?.text).not.toMatch(/also stands out/);
  });

  it("names a warning for the filter", () => {
    expect(warningInfo("not_at_source").label).toBe("Not at your source");
  });
});

describe("notes", () => {
  it("states facts about the run without a warning", () => {
    expect(labels("wind_fallback_used", "sparse_chip", "no_reference_mbsp_fallback")).toEqual([]);
    expect(notes(["no_reference_mbsp_fallback"])[0]).toMatch(/single-scene MBSP/);
    expect(notes(["no_plume", "surface_change"])).toEqual([]);
  });

  it("gives every other flag that is still raised a text of its own", () => {
    for (const flag of [
      "blind_ground",
      "source_mark_rejected",
      "source_plume_not_outlined",
      "source_test_unavailable",
      "sparse_chip",
      "source_outside_chip",
      "no_reference_mbsp_fallback",
      "wind_fallback_used",
      "composite_reference_unavailable",
      "composite_amf_spread",
    ])
      expect(notes([flag])).toEqual([expect.stringMatching(/^[A-Z].{40,}\.$/)]);
  });

  it("says that a spot without a rate can still be a plume", () => {
    // docs/methane_methods.md §8.12: of the marks of the mask rule, how many the test drops.
    expect(notes(["no_plume", "source_mark_rejected"])).toEqual([
      expect.stringMatching(
        /does not look like a plume.*can still be one.*43 of 68 false marks, and 16 of 150 real plumes/,
      ),
    ]);
  });

  it("does not speak of a single reference when there was none either", () => {
    const flags = ["composite_reference_unavailable", "no_reference_mbsp_fallback"];
    expect(notes(flags)).toEqual([expect.stringMatching(/single-scene MBSP/)]);
  });

  it("does not say that no other clear day exists, since only the five nearest are tried", () => {
    expect(notes(["composite_reference_unavailable"])).toEqual([
      expect.stringMatching(/among the five nearest of the same orbit and satellite/),
    ]);
  });

  it("never speaks of one comparison day, since a composite has five", () => {
    const flags = ["incomplete_reference", "reference_mismatch", "surface_change"];
    flags.push("possible_reference_contamination");
    const texts = labWarnings(flags).map((w) => w.text);
    texts.push(...notes(["blind_ground"], { n_hot_target: 4, n_hot_reference: 9 }));
    expect(texts.join(" ")).not.toMatch(/comparison day|two days|both days/);
  });

  it("keeps bright ground as a fact, because plumes were found as often on it", () => {
    expect(labels("blind_ground", "no_plume")).toEqual([]);
    expect(notes(["blind_ground", "no_plume"])).toEqual([
      expect.stringMatching(/too bright.*found about as often/),
    ]);
  });

  it("never drops a flag it does not know", () => {
    expect(notes(["brand_new_flag"])).toEqual(["brand_new_flag"]);
  });

  it("says for Sentinel-2C alone how its test went, also where no plume was found", () => {
    const note = notes(["no_plume"], { spacecraft: "Sentinel-2C" });
    expect(note).toEqual([
      expect.stringMatching(/source point set, 61% of UNEP's plumes.*as many as in 2A and 2B/),
    ]);
    // docs/methane_methods.md §8.12: where 2C does worse has to be said.
    expect(note[0]).toMatch(/above 1\.29 times UNEP's rate \(2A and 2B: 1\.16\)/);
    expect(note[0]).toMatch(/off by more than a factor of 1\.5, as with 2A and 2B/);
    expect(labels("no_plume")).toEqual([]);
    for (const spacecraft of ["Sentinel-2A", "Sentinel-2B"])
      expect(notes([], { spacecraft })).toEqual([]);
  });

  it("does not give the numbers of that test for a run of another kind", () => {
    const spacecraft = "Sentinel-2C";
    expect(notes([], { spacecraft }, { method: "mbsp" })).toEqual([
      expect.stringMatching(/\(MBSP\) works with 2C has not been tested/),
    ]);
    expect(notes([], { spacecraft }, { source: "ml", method: "ml_unet" })).toEqual([
      expect.stringMatching(/scan marked.*12% .* 2C images and for 9% in 2A and 2B/),
    ]);
  });

  it("mentions a flare as a fact, also right at the source", () => {
    expect(notes([], { n_hot_target: 0, n_hot_reference: 0 })).toEqual([]);
    expect(notes([], { n_hot_target: 16, n_hot_reference: 0, flare_distance_m: 641.3 })[0]).toMatch(
      /16 px in the target image, the nearest 641 m from the source/,
    );
    expect(notes([], { n_hot_target: 9, n_hot_reference: 0, flare_distance_m: 180 })[0]).toMatch(
      /9 px in the target image, the nearest 180 m from the source/,
    );
  });
});
