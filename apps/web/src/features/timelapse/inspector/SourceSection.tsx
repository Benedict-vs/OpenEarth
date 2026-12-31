import type { Aoi, Dataset, Product, RoiIn, RoiPreset } from "../../../api/types";
import { useTimelapseStore } from "../../../stores/timelapseStore";
import { Section } from "./Section";

interface Props {
  datasets: Dataset[] | undefined;
  products: Product[];
  productKey: string;
  aois: Aoi[] | undefined;
  roiPresets: RoiPreset[] | undefined;
  roi: RoiIn | null;
}

/** Where and what: region, dataset, product. */
export function SourceSection({ datasets, products, productKey, aois, roiPresets, roi }: Props) {
  const form = useTimelapseStore((s) => s.form);
  const setForm = useTimelapseStore((s) => s.setForm);

  return (
    <Section title="Source" hint="area">
      <label className="cut-field">
        <span>Region</span>
        <select value={form.roiSource} onChange={(e) => setForm({ roiSource: e.target.value })}>
          <option value="current">Current map ROI</option>
          {aois?.map((a) => (
            <option key={a.id} value={`aoi:${a.id}`}>
              AOI · {a.name}
            </option>
          ))}
          {roiPresets?.map((p) => (
            <option key={p.name} value={`preset:${p.name}`}>
              Preset · {p.name}
            </option>
          ))}
        </select>
      </label>
      {!roi ? (
        <p className="cut-note warn">No region — draw an ROI in Explore or pick one above.</p>
      ) : null}
      <div className="cut-field-row">
        <label className="cut-field">
          <span>Dataset</span>
          <select
            value={form.datasetId}
            onChange={(e) => setForm({ datasetId: e.target.value, productKey: "" })}
          >
            {datasets?.map((d) => (
              <option key={d.id} value={d.id}>
                {d.title}
              </option>
            ))}
          </select>
        </label>
        <label className="cut-field">
          <span>Product</span>
          <select value={productKey} onChange={(e) => setForm({ productKey: e.target.value })}>
            {products.map((p) => (
              <option key={p.key} value={p.key}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
      </div>
    </Section>
  );
}
