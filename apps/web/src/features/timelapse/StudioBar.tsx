import type { RoiIn } from "../../api/types";
import type { PacingSummary } from "../../lib/timelapse";

interface Props {
  roi: RoiIn | null;
  title: string;
  pacing: PacingSummary | null;
  /** Region and product are chosen. */
  setup: boolean;
  running: boolean;
  onNew: () => void;
}

/** The Studio's top bar: the flow steps and the clip's length. */
export function StudioBar({ roi, title, pacing, setup, running, onNew }: Props) {
  return (
    <header className="cut-bbar">
      <span className="cut-rec" aria-hidden />
      <span className="cut-brand">Studio</span>
      <div className="cut-flow" aria-label="Flow">
        {flowState(setup, running).map((s) => (
          <span key={s.label} className={`cut-flow-step ${s.state}`}>
            {s.label}
          </span>
        ))}
      </div>
      <span className="cut-clip mono">{clipTimecode(roi, title, pacing)}</span>
      <button className="mini cut-new" onClick={onNew} title="Clear the monitor for a new clip">
        ＋ New
      </button>
    </header>
  );
}

/** The four flow labels + their state for the top bar. */
function flowState(setup: boolean, running: boolean) {
  return [
    { label: "Area", state: setup ? "done" : "now" },
    { label: "Span", state: setup ? "done" : "" },
    { label: "Look", state: setup && !running ? "now" : setup ? "done" : "" },
    { label: "Render", state: running ? "now" : "" },
  ] as const;
}

function clipTimecode(
  roi: RoiIn | null,
  title: string,
  pacing: { frames: number; fps: number } | null,
): string {
  const name = title.trim() || (roi ? "Untitled clip" : "No region");
  if (!pacing) return name;
  const secs = pacing.fps > 0 ? pacing.frames / pacing.fps : 0;
  return `${name} · ${pacing.frames} frames · ${secs.toFixed(1)}s`;
}
