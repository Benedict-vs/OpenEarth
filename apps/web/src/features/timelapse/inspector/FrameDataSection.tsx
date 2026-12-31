import { useTimelapseStore } from "../../../stores/timelapseStore";
import { Section } from "./Section";

/** Honesty recap of the current recipe: what each frame will be made of. */
export function FrameDataSection({
  productIsRgb,
  nativeMaxDim,
}: {
  productIsRgb: boolean;
  nativeMaxDim: number | null;
}) {
  const form = useTimelapseStore((s) => s.form);

  return (
    <Section title="Frame data" hint="honesty">
      <FrameDataRow k="Composite" v={form.composite} highlight />
      <FrameDataRow k="Cloud gaps" v={productIsRgb ? cloudLabel(form.cloudMode) : "Gaps shown"} />
      <FrameDataRow k="Deflicker" v={productIsRgb && form.deflicker ? "Anchored ±20%" : "Off"} />
      <FrameDataRow
        k="Fallback"
        v={form.fallback ? "HLS 30 m on empty" : "Off"}
        highlight={form.fallback}
      />
      <FrameDataRow
        k="Resolution"
        v={
          nativeMaxDim && form.maxDim > nativeMaxDim
            ? `${form.maxDim} px · native ${nativeMaxDim}`
            : `${form.maxDim} px`
        }
      />
    </Section>
  );
}

function FrameDataRow({ k, v, highlight }: { k: string; v: string; highlight?: boolean }) {
  return (
    <div className="cut-kv">
      <span>{k}</span>
      <span className={highlight ? "hl" : ""}>{v}</span>
    </div>
  );
}

function cloudLabel(mode: string): string {
  if (mode === "fill") return "Forward-fill ≤ 2 windows";
  if (mode === "tint") return "Gaps flagged";
  return "Gaps shown";
}
