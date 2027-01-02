import type { Site, SiteIn, UnepComparison, UnepPlume, UnepSource } from "../api/types";
import { KM_PER_DEG } from "./analysisArea";
import { formatEmission, formatRate, RATE_RANGE_CAPTION, type NumberRow } from "./methane";

/** Map layers of the published outlines, bottom first; LabMap keeps them above a detection's own. */
export const UNEP_OUTLINE_LAYERS = ["unep-outline-edge", "unep-outline"] as const;

/** Half side of a site opened at a UNEP source: room to move the 10 km analysis area. */
const SITE_HALF_KM = 10;
/** Search period around the last Sentinel-2 plume: wide enough to offer reference days. */
const PERIOD_DAYS = 45;

export function siteContains(site: Site, lat: number, lon: number): boolean {
  const { west, south, east, north } = site.bbox;
  return lon >= west && lon <= east && lat >= south && lat <= north;
}

function shiftDay(day: string, days: number): string {
  return new Date(Date.parse(day) + days * 86_400_000).toISOString().slice(0, 10);
}

/** The watch site to create for a source; its name doubles as the key to find it again. */
export function siteForSource(source: UnepSource): SiteIn {
  const halfLat = SITE_HALF_KM / KM_PER_DEG;
  const halfLon = halfLat / Math.max(Math.cos((source.lat * Math.PI) / 180), 0.01);
  return {
    name: `UNEP source ${source.lat.toFixed(4)}, ${source.lon.toFixed(4)}`,
    bbox: {
      kind: "bbox",
      west: source.lon - halfLon,
      south: source.lat - halfLat,
      east: source.lon + halfLon,
      north: source.lat + halfLat,
    },
    ...(source.last_sentinel2
      ? {
          date_hint_start: shiftDay(source.last_sentinel2, -PERIOD_DAYS),
          date_hint_end: shiftDay(source.last_sentinel2, PERIOD_DAYS),
        }
      : {}),
  };
}

const percent = (share: number) => `${Math.round(share * 100)} %`;

/** UNEP's numbers for one plume next to ours. */
export function comparisonRows(
  plume: UnepPlume,
  ours: Parameters<typeof formatRate>[0],
): NumberRow[] {
  const rows: NumberRow[] = [
    { label: "UNEP's rate", value: formatEmission(plume.q_kg_h, plume.q_sigma_kg_h) },
    {
      label: "Our rate",
      value: plume.mask_in_outline == null ? "none" : formatRate(ours),
      ...(plume.mask_in_outline != null && ours.rate_range ? { hint: RATE_RANGE_CAPTION } : {}),
    },
  ];
  if (plume.mask_in_outline != null && plume.outline_covered != null) {
    rows.push(
      { label: "Our mask inside theirs", value: percent(plume.mask_in_outline) },
      { label: "Their outline covered", value: percent(plume.outline_covered) },
    );
  }
  return rows;
}

/** One sentence on what the comparison says; the rates only compare on the same plume. */
export function comparisonVerdict(plume: UnepPlume): string {
  if (plume.mask_in_outline == null) return "UNEP published a plume here; we found none.";
  if (plume.mask_in_outline === 0) {
    return "Our mask is somewhere else: the two rates are not about the same object.";
  }
  return "Our mask overlaps the plume UNEP published.";
}

/** Why the list is empty. A missing entry must never read as "no plume". */
export function noPlumeText(comparison: UnepComparison, sceneTime: string): string {
  return sceneTime.slice(0, 10) > comparison.table_end
    ? `This image is newer than UNEP's table, which ends on ${comparison.table_end}.`
    : "UNEP published no plume for this image in this area. That does not mean there was none: the table does not say whether UNEP looked at this image.";
}
