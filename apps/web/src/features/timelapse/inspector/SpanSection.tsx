import type { Dataset } from "../../../api/types";
import { productBounds, unionBounds, type DateBounds } from "../../../lib/coverage";
import { useTimelapseStore } from "../../../stores/timelapseStore";
import { PeriodPicker } from "../../explore/PeriodPicker";
import { Seg } from "../StudioControls";
import { Section } from "./Section";

/** Span coverage: the primary product, widened by the HLS step-down when it can serve it. */
function spanBounds(
  datasets: Dataset[] | undefined,
  datasetId: string,
  productKey: string,
  fallback: boolean,
): DateBounds {
  const primary = productBounds(datasets, datasetId, productKey);
  const hlsServes =
    fallback &&
    datasetId !== "hls" &&
    !!datasets?.find((d) => d.id === "hls")?.products.some((p) => p.key === productKey);
  return hlsServes ? unionBounds([primary, productBounds(datasets, "hls", productKey)]) : primary;
}

/** When: the period and how it is cut into frames. */
export function SpanSection({
  datasets,
  productKey,
}: {
  datasets: Dataset[] | undefined;
  productKey: string;
}) {
  const form = useTimelapseStore((s) => s.form);
  const setForm = useTimelapseStore((s) => s.setForm);

  return (
    <Section title="Span" hint="when">
      <PeriodPicker
        period={{ start: form.start, end: form.end }}
        onChange={(start, end) => setForm({ start, end })}
        label=""
        bounds={spanBounds(datasets, form.datasetId, productKey, form.fallback)}
      />
      <label className="cut-field">
        <span>Cadence</span>
        <Seg
          ariaLabel="Cadence"
          value={form.stepMode}
          onChange={(stepMode) => setForm({ stepMode })}
          options={[
            { value: "monthly", label: "Monthly" },
            { value: "quarterly", label: "Quarterly" },
            { value: "interval", label: "Interval" },
          ]}
        />
      </label>
      {form.stepMode === "interval" ? (
        <div className="cut-field-row">
          <label className="cut-num" title="How far apart consecutive frames start">
            Every (days)
            <input
              type="number"
              min={1}
              value={form.intervalDays}
              onChange={(e) => setForm({ intervalDays: Number(e.target.value) })}
            />
          </label>
          <label
            className="cut-num"
            title="Days of scenes averaged into each frame (defaults to the interval)"
          >
            Window (days)
            <input
              type="number"
              min={1}
              placeholder="= interval"
              value={form.windowDays ?? ""}
              onChange={(e) =>
                setForm({ windowDays: e.target.value ? Number(e.target.value) : null })
              }
            />
          </label>
        </div>
      ) : null}
    </Section>
  );
}
