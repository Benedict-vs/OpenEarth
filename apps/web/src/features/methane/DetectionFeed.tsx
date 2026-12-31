import { useState } from "react";
import { useDetections } from "../../api/methaneQueries";
import type { Detection } from "../../api/types";
import {
  BELOW_FLOOR_TAG,
  type FeedFilter,
  isFeedFilterActive,
  matchesFeedFilter,
  tagCounts,
} from "../../lib/feedFilter";
import {
  ML_Q_CAPTION,
  NOISE_FLOOR_TOOLTIP,
  disagreementBadge,
  formatEmission,
} from "../../lib/methane";
import { FLAG_HINTS } from "../../lib/qcFlags";
import { useMethaneStore } from "../../stores/methaneStore";

type SourceFilter = "all" | "physics" | "ml";

export function DetectionFeed() {
  const site = useMethaneStore((s) => s.selectedSite);
  const selectedId = useMethaneStore((s) => s.selectedDetectionId);
  const select = useMethaneStore((s) => s.selectDetection);
  const feedFilter = useMethaneStore((s) => s.feedFilter);
  const clearFeedFilter = useMethaneStore((s) => s.clearFeedFilter);
  const [filter, setFilter] = useState<SourceFilter>("all");
  const { data: detections } = useDetections(site?.id ?? null, filter === "all" ? null : filter);

  if (!site) return <p className="muted">Select a site to see its detections.</p>;

  const shown = (detections ?? []).filter((d) => matchesFeedFilter(d, feedFilter));

  return (
    <>
      <div className="source-filter">
        {(["all", "physics", "ml"] as const).map((f) => (
          <button
            key={f}
            className={filter === f ? "toggle active" : "toggle"}
            onClick={() => setFilter(f)}
          >
            {f === "all" ? "All" : f === "ml" ? "ML" : "Physics"}
          </button>
        ))}
      </div>
      {detections && detections.length > 0 ? (
        <FeedFilterPanel detections={detections} shownCount={shown.length} />
      ) : null}
      {!detections || detections.length === 0 ? (
        <p className="muted">No detections yet.</p>
      ) : shown.length === 0 ? (
        <p className="muted feed-filter-empty">
          No detections match the filter.{" "}
          <button className="mini" onClick={clearFeedFilter}>
            Clear filter
          </button>
        </p>
      ) : (
        <ul className="detection-feed">
          {shown.map((d) => (
            <DetectionCard
              key={d.id}
              detection={d}
              active={selectedId === d.id}
              onClick={() => select(d.id)}
            />
          ))}
        </ul>
      )}
    </>
  );
}

const MODE_LABEL = { require: "showing only these", exclude: "hidden" } as const;

function tagHint(tag: string): string {
  return tag === BELOW_FLOOR_TAG ? NOISE_FLOOR_TOOLTIP : (FLAG_HINTS[tag] ?? "QC flag");
}

/**
 * Filter the feed by QC flag (and method). Chips list the tags present at this
 * site with their counts, plus any active tag that is absent here — an active
 * filter must never be invisible, since the filter is kept across site switches.
 */
function FeedFilterPanel({
  detections,
  shownCount,
}: {
  detections: Detection[];
  shownCount: number;
}) {
  const feedFilter = useMethaneStore((s) => s.feedFilter);
  const cycleTag = useMethaneStore((s) => s.cycleTagFilter);
  const setMethod = useMethaneStore((s) => s.setMethodFilter);
  const clear = useMethaneStore((s) => s.clearFeedFilter);
  const active = isFeedFilterActive(feedFilter);
  const [open, setOpen] = useState(active);

  const counts = tagCounts(detections);
  const present = new Set(counts.map(([tag]) => tag));
  const chips: [string, number][] = [
    ...counts,
    ...Object.keys(feedFilter.tags)
      .filter((tag) => !present.has(tag))
      .map((tag): [string, number] => [tag, 0]),
  ];
  const methods = new Set(detections.map((d) => d.method));
  const nActive = Object.keys(feedFilter.tags).length + (feedFilter.method !== "all" ? 1 : 0);

  return (
    <div className="feed-filter">
      <div className="feed-filter-bar">
        <button
          className="feed-filter-toggle"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? "▾" : "▸"} Filter{active ? ` · ${nActive} active` : ""}
        </button>
        <span className="muted feed-filter-count">
          {shownCount} of {detections.length}
        </span>
        {active ? (
          <button className="mini" onClick={clear}>
            Clear
          </button>
        ) : null}
      </div>
      {open ? (
        <div className="feed-filter-body">
          {methods.size > 1 || feedFilter.method !== "all" ? (
            <div className="source-filter">
              {(["all", "mbmp", "mbsp"] as const).map((m) => (
                <button
                  key={m}
                  className={feedFilter.method === m ? "toggle active" : "toggle"}
                  onClick={() => setMethod(m)}
                >
                  {m === "all" ? "Any method" : m.toUpperCase()}
                </button>
              ))}
            </div>
          ) : null}
          {chips.length === 0 ? (
            <p className="muted">No QC flags at this site.</p>
          ) : (
            <div className="tag-chips">
              {chips.map(([tag, n]) => (
                <TagChip
                  key={tag}
                  tag={tag}
                  count={n}
                  mode={feedFilter.tags[tag]}
                  onClick={() => cycleTag(tag)}
                />
              ))}
            </div>
          )}
          <p className="muted feed-filter-help">Click a flag: show only → hide → off.</p>
        </div>
      ) : null}
    </div>
  );
}

function TagChip({
  tag,
  count,
  mode,
  onClick,
}: {
  tag: string;
  count: number;
  mode: FeedFilter["tags"][string] | undefined;
  onClick: () => void;
}) {
  const state = mode ? ` — ${MODE_LABEL[mode]}` : "";
  return (
    <button
      className={`tag-chip${mode ? ` ${mode}` : ""}`}
      aria-pressed={mode !== undefined}
      title={`${tagHint(tag)}${state}`}
      onClick={onClick}
    >
      {mode === "require" ? "✓ " : mode === "exclude" ? "✕ " : ""}
      <span className="tag-label">{tag === BELOW_FLOOR_TAG ? "below noise floor" : tag}</span>
      <span className="tag-count">{count}</span>
    </button>
  );
}

function DetectionCard({
  detection,
  active,
  onClick,
}: {
  detection: Detection;
  active: boolean;
  onClick: () => void;
}) {
  const noPlume = detection.flags.includes("no_plume");
  const isMl = detection.source === "ml";
  const agreement = isMl ? disagreementBadge(detection.physics_agreement) : null;
  return (
    <li className={active ? "detection-card active" : "detection-card"} onClick={onClick}>
      <div className="card-top">
        <span className="card-date">{detection.scene_time_utc.slice(0, 10)}</span>
        <span className={`status-chip ${detection.status}`}>{detection.status}</span>
      </div>
      <div className="card-q">
        {noPlume ? (
          <span className="muted">no plume ≥ kσ</span>
        ) : isMl ? (
          <span title={ML_Q_CAPTION}>
            {formatEmission(detection.q_kg_h, detection.q_sigma_kg_h, { approx: true })}
          </span>
        ) : (
          formatEmission(detection.q_kg_h, detection.q_sigma_kg_h)
        )}
      </div>
      <div className="card-meta">
        <span className={`source-badge ${detection.source}`}>{detection.source}</span>
        <span className="method-tag">{detection.method.toUpperCase()}</span>
        {agreement ? (
          <span className={agreement.className} title="Physics vs ML agreement">
            {agreement.label}
          </span>
        ) : null}
        {isMl && detection.score != null ? (
          <span className="score-tag" title="Max candidate probability">
            score {detection.score.toFixed(2)}
          </span>
        ) : null}
        {detection.below_noise_floor ? (
          <span className="floor-chip" title={NOISE_FLOOR_TOOLTIP}>
            below noise floor
          </span>
        ) : null}
        {detection.emit_matches != null && detection.emit_matches > 0 ? (
          <span className="emit-tag" title="Coincident EMIT plume(s)">
            EMIT ×{detection.emit_matches}
          </span>
        ) : null}
        {detection.flags
          .filter((f) => f !== "no_plume")
          .map((f) => (
            <span key={f} className="flag-tag" title={FLAG_HINTS[f] ?? "QC flag"}>
              {f}
            </span>
          ))}
      </div>
    </li>
  );
}
