/** The detection feed's filter by QC flag and method (pure). */
import type { Detection } from "../api/types";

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
