import { useTimelapseStore } from "../../../stores/timelapseStore";
import { Seg, Slider } from "../StudioControls";
import { Section } from "./Section";

/** Colour grade — display only, so it is off for scientific products. */
export function GradeSection({ productIsRgb }: { productIsRgb: boolean }) {
  const form = useTimelapseStore((s) => s.form);
  const setForm = useTimelapseStore((s) => s.setForm);

  return (
    <Section title="Grade" hint={productIsRgb ? "colour" : "display only"}>
      <Seg
        ariaLabel="Grade curve"
        value={form.gradeCurve}
        disabled={!productIsRgb}
        onChange={(gradeCurve) => setForm({ gradeCurve })}
        options={[
          { value: "natural", label: "Natural" },
          { value: "vivid", label: "Vivid" },
          { value: "cinematic", label: "Cinematic" },
        ]}
      />
      <Slider
        label="Brightness"
        value={form.gradeBrightness}
        min={-0.5}
        max={0.5}
        step={0.01}
        display={signed(form.gradeBrightness)}
        disabled={!productIsRgb}
        onChange={(gradeBrightness) => setForm({ gradeBrightness })}
      />
      <Slider
        label="Contrast"
        value={form.gradeContrast}
        min={-0.5}
        max={0.5}
        step={0.01}
        display={signed(form.gradeContrast)}
        disabled={!productIsRgb}
        onChange={(gradeContrast) => setForm({ gradeContrast })}
      />
      <Slider
        label="Saturation"
        value={form.gradeSaturation}
        min={0}
        max={2}
        step={0.01}
        display={form.gradeSaturation.toFixed(2)}
        disabled={!productIsRgb}
        onChange={(gradeSaturation) => setForm({ gradeSaturation })}
      />
    </Section>
  );
}

function signed(v: number): string {
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}`;
}
