import type { PacingSummary } from "../../../lib/timelapse";
import { useTimelapseStore } from "../../../stores/timelapseStore";
import { Seg, Slider } from "../StudioControls";
import { Section } from "./Section";

/** Pacing, smoothing and movie format. */
export function MotionSection({ pacing }: { pacing: PacingSummary | null }) {
  const form = useTimelapseStore((s) => s.form);
  const setForm = useTimelapseStore((s) => s.setForm);

  return (
    <Section title="Motion" hint="pacing">
      <Seg
        ariaLabel="Pacing mode"
        value={form.authoringMode}
        onChange={(authoringMode) => setForm({ authoringMode })}
        options={[
          { value: "fps", label: "Frame rate", title: "Pick the frames per second directly" },
          { value: "duration", label: "Duration", title: "Pick a length; the fps is derived" },
        ]}
      />
      {form.authoringMode === "fps" ? (
        <Slider
          label="Speed"
          value={form.fps}
          min={1}
          max={30}
          step={1}
          display={`${form.fps} fps`}
          onChange={(fps) => setForm({ fps })}
        />
      ) : (
        <Slider
          label="Length"
          value={form.durationS}
          min={2}
          max={60}
          step={1}
          display={`${form.durationS} s`}
          onChange={(durationS) => setForm({ durationS })}
        />
      )}
      {pacing ? <p className="cut-pacing mono">{pacing.label}</p> : null}
      <div className="cut-field-row">
        <label className="cut-field">
          <span>Smoothing</span>
          <Seg
            ariaLabel="Smoothing"
            value={String(form.tween)}
            onChange={(v) => setForm({ tween: Number(v) })}
            options={[
              { value: "0", label: "Off" },
              { value: "1", label: "2×" },
              { value: "3", label: "4×" },
            ]}
          />
        </label>
        <label className="cut-field">
          <span>Format</span>
          <Seg
            ariaLabel="Format"
            value={form.format}
            onChange={(format) => setForm({ format })}
            options={[
              { value: "mp4", label: "MP4" },
              { value: "webm", label: "WebM" },
              { value: "gif", label: "GIF" },
            ]}
          />
        </label>
      </div>
    </Section>
  );
}
