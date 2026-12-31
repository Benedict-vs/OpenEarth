import { create } from "zustand";
import type { Site } from "../api/types";
import { type AnalysisArea, defaultAnalysisArea } from "../lib/analysisArea";
import { EMPTY_FEED_FILTER, type FeedFilter, nextTagMode } from "../lib/feedFilter";

export interface RunParams {
  method: "mbmp" | "mbsp";
  referenceMode: "single" | "composite";
  kSigma: number;
  minAreaPx: number;
  seed: number;
}

export interface JobProgress {
  jobId: string;
  step: number;
  total: number;
  message: string | null;
  status: "running" | "done" | "error";
  detail?: string;
}

interface MethaneState {
  selectedSite: Site | null;
  dates: { start: string; end: string };
  targetSceneId: string | null;
  /** The target scene's acquisition time — needed to mint its RGB preview tiles. */
  targetSceneTime: string | null;
  /** "auto" selects a reference server-side (MBMP); or an explicit scene id. */
  referenceSceneId: string | "auto";
  /** The pinned reference's acquisition time (null while "auto") — for Δt display. */
  referenceSceneTime: string | null;
  params: RunParams;
  selectedDetectionId: string | null;
  job: JobProgress | null;
  /** EMIT plume overlay on the Lab map (independent evidence, not our detections). */
  emitPlumesEnabled: boolean;
  /** UNEP's known sources on the map and its result beside ours (never an input to a run). */
  unepEnabled: boolean;
  /** The chip-sized sub-area analyzed within the site (site ROIs are browse-scale). */
  analysisArea: AnalysisArea | null;
  /** True while the next Lab-map click recentres the analysis area. */
  placingArea: boolean;
  /** Optional known emitter location: anchors plume selection (sent as source_lonlat). */
  sourcePoint: { lat: number; lon: number } | null;
  /** True while the next Lab-map click sets the source point. */
  placingSource: boolean;
  /** True-colour preview of the target scene on the Lab map (helps area selection). */
  rgbPreviewEnabled: boolean;
  /** ΔXCH4 detection overlay visibility + opacity (bare-eye RGB comparison). */
  overlayVisible: boolean;
  overlayOpacity: number;
  /** Detection-feed filter by warning / method. Kept across site switches on purpose:
   * hiding “Not at your source” is an audit stance, not a per-site choice. */
  feedFilter: FeedFilter;

  selectSite(site: Site | null): void;
  setDates(start: string, end: string): void;
  setTarget(sceneId: string | null, time?: string | null): void;
  /**
   * Pinning a scene forces single-reference mode (the API refuses composite + a pin);
   * "auto" removes the pin and goes back to the automatic reference.
   */
  setReference(sceneId: string | "auto", time?: string | null): void;
  setParams(params: Partial<RunParams>): void;
  selectDetection(id: string | null): void;
  setJob(job: JobProgress | null): void;
  setEmitPlumes(enabled: boolean): void;
  setUnep(enabled: boolean): void;
  setAnalysisArea(area: Partial<AnalysisArea>): void;
  setPlacingArea(placing: boolean): void;
  setSourcePoint(point: { lat: number; lon: number } | null): void;
  setPlacingSource(placing: boolean): void;
  setRgbPreview(enabled: boolean): void;
  setOverlayVisible(visible: boolean): void;
  setOverlayOpacity(opacity: number): void;
  /** Cycle one tag's filter mode: off → show only → hide → off. */
  cycleTagFilter(tag: string): void;
  setMethodFilter(method: FeedFilter["method"]): void;
  clearFeedFilter(): void;
}

const DEFAULT_PARAMS: RunParams = {
  method: "mbmp",
  referenceMode: "composite",
  kSigma: 2,
  minAreaPx: 5,
  seed: 0,
};

/**
 * Without the pinned reference. Pinning switched the mode to single, so unpinning switches
 * it back: a scene pinned once must not leave every later run on one reference.
 */
function unpinned(
  s: Pick<MethaneState, "referenceSceneId" | "params">,
): Pick<MethaneState, "referenceSceneId" | "referenceSceneTime" | "params"> {
  const wasPinned = s.referenceSceneId !== "auto";
  return {
    referenceSceneId: "auto",
    referenceSceneTime: null,
    params: wasPinned ? { ...s.params, referenceMode: DEFAULT_PARAMS.referenceMode } : s.params,
  };
}

/** Seed the date range from a site's date hint (or a neutral fallback). */
function datesFromSite(site: Site | null): { start: string; end: string } {
  if (site?.date_hint_start && site?.date_hint_end) {
    return { start: site.date_hint_start, end: site.date_hint_end };
  }
  return { start: "2024-06-01", end: "2024-09-01" };
}

export const useMethaneStore = create<MethaneState>()((set) => ({
  selectedSite: null,
  dates: datesFromSite(null),
  targetSceneId: null,
  targetSceneTime: null,
  referenceSceneId: "auto",
  referenceSceneTime: null,
  params: DEFAULT_PARAMS,
  selectedDetectionId: null,
  job: null,
  emitPlumesEnabled: false,
  unepEnabled: false,
  analysisArea: null,
  placingArea: false,
  sourcePoint: null,
  placingSource: false,
  rgbPreviewEnabled: true,
  overlayVisible: true,
  overlayOpacity: 0.85,
  feedFilter: EMPTY_FEED_FILTER,

  selectSite: (site) =>
    set((s) => ({
      selectedSite: site,
      dates: datesFromSite(site),
      targetSceneId: null,
      targetSceneTime: null,
      ...unpinned(s),
      selectedDetectionId: null,
      analysisArea: site ? defaultAnalysisArea(site) : null,
      placingArea: false,
      sourcePoint: null,
      placingSource: false,
    })),
  setDates: (start, end) => set({ dates: { start, end } }),
  setTarget: (sceneId, time = null) =>
    set((s) => ({
      targetSceneId: sceneId,
      targetSceneTime: sceneId ? time : null,
      // A scene cannot be its own reference — promoting the pin to target unpins it.
      ...(sceneId != null && sceneId === s.referenceSceneId ? unpinned(s) : {}),
    })),
  setReference: (sceneId, time = null) =>
    set((s) =>
      sceneId === "auto"
        ? unpinned(s)
        : {
            referenceSceneId: sceneId,
            referenceSceneTime: time,
            params: { ...s.params, referenceMode: "single" },
          },
    ),
  setParams: (params) =>
    set((s) => ({
      params: { ...s.params, ...params },
      // Composite medians its own members — a pinned single reference contradicts it.
      ...(params.referenceMode === "composite"
        ? { referenceSceneId: "auto", referenceSceneTime: null }
        : {}),
    })),
  selectDetection: (id) => set({ selectedDetectionId: id }),
  setJob: (job) => set({ job }),
  setEmitPlumes: (enabled) => set({ emitPlumesEnabled: enabled }),
  setUnep: (enabled) => set({ unepEnabled: enabled }),
  setAnalysisArea: (area) =>
    set((s) => (s.analysisArea ? { analysisArea: { ...s.analysisArea, ...area } } : s)),
  // One map-click mode at a time: arming one disarms the other.
  setPlacingArea: (placing) =>
    set(placing ? { placingArea: true, placingSource: false } : { placingArea: false }),
  setSourcePoint: (point) => set({ sourcePoint: point }),
  setPlacingSource: (placing) =>
    set(placing ? { placingSource: true, placingArea: false } : { placingSource: false }),
  setRgbPreview: (enabled) => set({ rgbPreviewEnabled: enabled }),
  setOverlayVisible: (visible) => set({ overlayVisible: visible }),
  setOverlayOpacity: (opacity) => set({ overlayOpacity: opacity }),
  cycleTagFilter: (tag) =>
    set((s) => {
      const tags = { ...s.feedFilter.tags };
      const next = nextTagMode(tags[tag]);
      if (next) tags[tag] = next;
      else delete tags[tag];
      return { feedFilter: { ...s.feedFilter, tags } };
    }),
  setMethodFilter: (method) => set((s) => ({ feedFilter: { ...s.feedFilter, method } })),
  clearFeedFilter: () => set({ feedFilter: EMPTY_FEED_FILTER }),
}));

/**
 * True while the Lab still shows the site a job was submitted from. Job
 * callbacks outlive site switches: a run finishing after the user moved on
 * must refresh the feed but not hijack the new site's selection (and map).
 */
export function isStillOnSite(siteId: number | null): boolean {
  return useMethaneStore.getState().selectedSite?.id === siteId;
}

/** Whether the next map click places the area or the source point, not what lies under it. */
export function isPlacing(): boolean {
  const { placingArea, placingSource } = useMethaneStore.getState();
  return placingArea || placingSource;
}
