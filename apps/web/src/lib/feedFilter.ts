/** The detection feed's filter by warning and method (pure). */
import type { Detection } from "../api/types";
import { labWarnings } from "./warnings";

/** A tag filter's per-tag mode: "require" shows only cards carrying the tag, "exclude" hides them. */
export type TagFilterMode = "require" | "exclude";

export interface FeedFilter {
  tags: Record<string, TagFilterMode>;
  method: "all" | "mbmp" | "mbsp";
}

export const EMPTY_FEED_FILTER: FeedFilter = { tags: {}, method: "all" };

/** The filterable tags of one detection: the ids of its warnings. */
export function detectionTags(d: Pick<Detection, "flags">): string[] {
  return labWarnings(d.flags).map((w) => w.id);
}

/** Tag → number of detections carrying it, most common first (ties alphabetical). */
export function tagCounts(detections: readonly Pick<Detection, "flags">[]): [string, number][] {
  const counts = new Map<string, number>();
  for (const d of detections) {
    for (const tag of detectionTags(d)) counts.set(tag, (counts.get(tag) ?? 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/** Every required tag present, no excluded tag present, and the method matches. */
export function matchesFeedFilter(
  d: Pick<Detection, "flags" | "method">,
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
