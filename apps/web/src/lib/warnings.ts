/** What the Lab says about a result: three plain warnings (plus one for ML), and notes.
 *
 * The detector raises finer flags. Only those that held up on UNEP's images became a warning,
 * several of them under one name (docs/methane_methods.md §8.8). A note states a fact about
 * the run. It did not tell right results from wrong ones there. */
import type { DetectionDetail } from "../api/types";

export interface LabWarning {
  id: string;
  label: string;
  /** What it means, in one text: also the tooltip where there is no room for it. */
  text: string;
}

interface WarningSpec {
  id: string;
  label: string;
  /** Detector flag → why it was raised. */
  flags: Record<string, string>;
  /** What follows from it, whichever flag raised it. Also stands alone, in the feed's filter. */
  meaning: string;
}

const WARNINGS: readonly WarningSpec[] = [
  {
    id: "not_at_source",
    label: "Not at your source",
    flags: { source_not_in_mask: "The marked spot does not touch your source point." },
    meaning:
      "The rate belongs to the marked spot, not to your source. “Source → mask” says how far off it is: a few hundred metres can still be the same plume, more than 1 km almost never was in our test.",
  },
  {
    id: "comparison_unusable",
    label: "Comparison image unusable",
    flags: {
      incomplete_reference:
        "The comparison image has data for less than 95% of the area (or of the 2 km around the source).",
      reference_mismatch:
        "More than 12% of the area (or of the 2 km around the source) looks different in the target and the comparison image: cloud, cloud shadow, snow or flooding in one of them.",
    },
    meaning:
      "A bad comparison image can hide a plume or read as one. Pin a clear day as reference. If the target image itself is cloudy, no other day helps.",
  },
  {
    id: "looks_like_ground",
    label: "Looks like ground, not gas",
    flags: {
      surface_change:
        "The ground under the mark changed brightness by more than 10% between the target and the comparison image (soot, a burn scar, water, construction).",
      surface_correlated:
        "The mark follows a pattern in visible light, where methane cannot be seen.",
      lut_hi_clipped_mask: "The signal is stronger than the conversion to methane covers.",
      possible_reference_contamination: "The same spot also stands out in the comparison image.",
    },
    meaning:
      "The method can mistake ground for methane. Look at the image before you trust the rate.",
  },
  {
    id: "ml_negative",
    label: "ML footprint is negative",
    flags: {
      net_negative_ime: "The area marked by the model holds less methane than its surroundings.",
    },
    meaning: "A negative footprint is unlikely to be a plume. The rate is shown as computed.",
  },
];

const NOTES: Record<string, string> = {
  blind_ground:
    "More than 20% of the ground (within 1 km of the source, if one is set) is too bright for the conversion to methane in both images, or has no usable data. Without a source point, a plume over it looks weaker or vanishes. In our test plumes were still found about as often as elsewhere.",
  source_mark_rejected:
    "Something at the source stands out, but it does not look like a plume that starts there, so no rate is given. It can still be one: in our test this took away 43 of 68 false marks, and 16 of 150 real plumes.",
  source_plume_not_outlined:
    "The signal at the source looks like a plume, but too little of it is above the threshold k to outline it, so the source gets no rate. A lower k or a smaller minimum area may show it.",
  source_test_unavailable:
    "There is too little data around the source, or the area is too small, to test for a plume there. So only the older rule was used, which misses more plumes and gives more false rates.",
  sparse_chip: "Less than 70% of the area has data in the target image.",
  source_outside_chip:
    "The source point lies outside the analysis area and was not used. Centre the area on the source.",
  no_reference_mbsp_fallback:
    "No comparison day qualified (≤ 30% cloud, 1 to 120 days away), so this is a single-scene MBSP result. Pin a reference to run MBMP.",
  wind_fallback_used: "ERA5-Land has no data here, so the coarser global ERA5 wind was used.",
  composite_reference_unavailable:
    "A composite needs at least three usable days among the five nearest of the same orbit and satellite. There were fewer, so a single day was used.",
  composite_amf_spread:
    "The images of the composite reference differ widely in sun and viewing angle, so its conversion to methane is only approximate.",
};

/** What the tests of Sentinel-2C against 2A and 2B showed (docs/methane_methods.md §8.12, for the
 * scan §8.11), for the three ways to read an image. */
const SENTINEL_2C = {
  mbmp: "Sentinel-2C image. In our test with the source point set, 61% of UNEP's plumes of 2 t/h or more were found in 2C images, as many as in 2A and 2B images. The 2C rates read higher: half of them were above 1.29 times UNEP's rate (2A and 2B: 1.16). Half were off by more than a factor of 1.5, as with 2A and 2B.",
  mbsp: "Sentinel-2C image. Our test of 2C images was done with a comparison image (MBMP). How well a single image (MBSP) works with 2C has not been tested.",
  ml: "Sentinel-2C image. In our test the scan marked a spot near the source for 12% of the known plumes in 2C images and for 9% in 2A and 2B images, so it misses most of them with any satellite.",
};

/** Says something about the plume search itself and is shown in place of a rate. */
const NO_PLUME = "no_plume";

/** The warnings of a detection, in a fixed order. */
export function labWarnings(flags: readonly string[]): LabWarning[] {
  return WARNINGS.flatMap((w) => {
    const reasons = Object.keys(w.flags).filter((f) => flags.includes(f));
    if (!reasons.length) return [];
    const text = [...reasons.map((f) => w.flags[f]), w.meaning].join(" ");
    return [{ id: w.id, label: w.label, text }];
  });
}

/** The name and the general meaning of a warning, for the feed's filter. */
export function warningInfo(id: string): { label: string; meaning: string } {
  const spec = WARNINGS.find((w) => w.id === id);
  return { label: spec?.label ?? id, meaning: spec?.meaning ?? "" };
}

/** Facts about the run, not warnings. */
export function labNotes(
  detail: Pick<DetectionDetail, "flags" | "method" | "result" | "source">,
): string[] {
  const known = new Set([NO_PLUME, ...WARNINGS.flatMap((w) => Object.keys(w.flags))]);
  // Then there was no single image either, and the other note says so.
  const noReference = detail.flags.includes("no_reference_mbsp_fallback");
  const notes = detail.flags
    .filter((f) => !known.has(f) && !(noReference && f === "composite_reference_unavailable"))
    // A flag that this version of the app does not know is shown by its name, never dropped.
    .map((f) => NOTES[f] ?? f);
  const result = (detail.result ?? {}) as Record<string, unknown>;
  if (result.spacecraft === "Sentinel-2C")
    notes.push(
      SENTINEL_2C[detail.source === "ml" ? "ml" : detail.method === "mbsp" ? "mbsp" : "mbmp"],
    );
  const flare = flareNote(result);
  return flare ? [...notes, flare] : notes;
}

function flareNote(result: Record<string, unknown>): string | null {
  const images = [
    ["target", result.n_hot_target],
    ["comparison", result.n_hot_reference],
  ].filter((d): d is [string, number] => typeof d[1] === "number" && d[1] > 0);
  if (!images.length) return null;
  const where = images.map(([image, n]) => `${n} px in the ${image} image`).join(", ");
  const distance = result.flare_distance_m;
  const nearest =
    typeof distance === "number" ? `, the nearest ${Math.round(distance)} m from the source` : "";
  return `Burning gas flares in the area (${where}${nearest}). Their pixels are left out.`;
}
