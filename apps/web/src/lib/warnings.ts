/** What the Lab says about a result: five plain warnings (plus one for ML), and notes.
 *
 * The detector raises finer flags. Only those that passed the test on UNEP's images became a
 * warning, several of them under one name (docs/methane_methods.md §8.7). A note states a fact
 * about the run and is no reason to doubt it. */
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
  /** What follows from it, whichever flag raised it. */
  meaning: string;
}

const WARNINGS: readonly WarningSpec[] = [
  {
    id: "not_at_source",
    label: "Not at your source",
    flags: { source_not_in_mask: "The marked spot does not touch your source point." },
    meaning:
      "So the rate is not that source's rate. “Source → mask” says how far off it is: a few hundred metres can still be the same plume, more than 1 km never was in our test.",
  },
  {
    id: "comparison_unusable",
    label: "Comparison day unusable",
    flags: {
      incomplete_reference:
        "The comparison image has data for less than 95% of the area (or of the 2 km around the source).",
      reference_mismatch:
        "More than 12% of the area (or of the 2 km around the source) looks different on the two days: cloud, cloud shadow, snow or flooding in one of them.",
    },
    meaning:
      "That can hide a plume or read as one. Pin another comparison day. If the target image itself is cloudy, no other day helps.",
  },
  {
    id: "ground_too_bright",
    label: "Ground too bright to tell",
    flags: {
      blind_ground:
        "More than 20% of the ground (within 1 km of the source, if one is set) is too bright for the conversion to methane on both days, or has no usable data.",
    },
    meaning:
      "A plume over it is weakened or vanishes: “no plume” is not an answer here, and a rate can be too low.",
  },
  {
    id: "looks_like_ground",
    label: "Looks like ground, not gas",
    flags: {
      surface_change:
        "The ground under the mark changed brightness by more than 10% between the two days (soot, a burn scar, water, construction).",
      surface_correlated:
        "The mark follows a pattern in visible light, where methane cannot be seen.",
      lut_hi_clipped_mask: "The signal is stronger than the conversion to methane covers.",
      possible_reference_contamination: "The same spot also stands out on the comparison day.",
    },
    meaning:
      "The method can mistake that for methane. Look at the image before you trust the rate.",
  },
  {
    id: "flare_at_source",
    label: "Flare at the source",
    flags: {
      flare_at_source: "A gas flare burns within 300 m of your source on one of the two days.",
    },
    meaning:
      "Its heat covers methane next to it: “no plume” is not an answer here, and a rate can be wrong.",
  },
  {
    id: "ml_negative",
    label: "ML footprint is negative",
    flags: {
      net_negative_ime: "The area marked by the model holds less methane than its surroundings.",
    },
    meaning: "So it is unlikely to be a plume. The rate is shown as computed.",
  },
];

const NOTES: Record<string, string> = {
  sparse_chip: "Less than 70% of the area has data in the target image.",
  source_outside_chip:
    "The source point lies outside the analysis area and was not used. Centre the area on the source.",
  no_reference_mbsp_fallback:
    "No comparison day qualified (≤ 30% cloud, 1 to 120 days away), so this is a single-scene MBSP result. Pin a reference to run MBMP.",
  wind_fallback_used: "ERA5-Land has no data here, so the coarser global ERA5 wind was used.",
  composite_reference_unavailable:
    "Too few images of the same orbit for a composite reference, so a single one was used.",
  composite_amf_spread:
    "The images of the composite reference differ widely in sun and viewing angle, so its conversion to methane is only approximate.",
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

/** Facts about the run that are no reason to doubt it, one sentence each. */
export function labNotes(detail: Pick<DetectionDetail, "flags" | "result">): string[] {
  const known = new Set([NO_PLUME, ...WARNINGS.flatMap((w) => Object.keys(w.flags))]);
  const notes = detail.flags
    .filter((f) => !known.has(f))
    // A flag that this version of the app does not know is shown by its name, never dropped.
    .map((f) => NOTES[f] ?? f);
  const flare = flareNote((detail.result ?? {}) as Record<string, unknown>);
  return flare ? [...notes, flare] : notes;
}

function flareNote(result: Record<string, unknown>): string | null {
  const days = [
    ["target", result.n_hot_target],
    ["comparison", result.n_hot_reference],
  ].filter((d): d is [string, number] => typeof d[1] === "number" && d[1] > 0);
  if (!days.length) return null;
  const where = days.map(([day, n]) => `${n} px on the ${day} day`).join(", ");
  const distance = result.flare_distance_m;
  const nearest =
    typeof distance === "number" ? `, the nearest ${Math.round(distance)} m from the source` : "";
  return `Burning gas flares in the area (${where}${nearest}). Their pixels are left out.`;
}
