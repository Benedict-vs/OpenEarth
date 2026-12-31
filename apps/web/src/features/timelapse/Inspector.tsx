import type { Aoi, Dataset, Product, RoiIn, RoiPreset } from "../../api/types";
import type { PacingSummary } from "../../lib/timelapse";
import { AdvancedPanel } from "./AdvancedPanel";
import { FrameDataSection } from "./inspector/FrameDataSection";
import { GradeSection } from "./inspector/GradeSection";
import { LookSection } from "./inspector/LookSection";
import { MotionSection } from "./inspector/MotionSection";
import { SourceSection } from "./inspector/SourceSection";
import { SpanSection } from "./inspector/SpanSection";

interface Props {
  datasets: Dataset[] | undefined;
  products: Product[];
  productKey: string;
  productIsRgb: boolean;
  aois: Aoi[] | undefined;
  roiPresets: RoiPreset[] | undefined;
  roi: RoiIn | null;
  nativeMaxDim: number | null;
  pacing: PacingSummary | null;
  running: boolean;
  onRender: (draft: boolean) => void;
  submitError: string | null;
}

/** The Cut inspector: the authoring stack, top-to-bottom, with a sticky run row. */
export function Inspector({
  datasets,
  products,
  productKey,
  productIsRgb,
  aois,
  roiPresets,
  roi,
  nativeMaxDim,
  pacing,
  running,
  onRender,
  submitError,
}: Props) {
  const canRender = !!roi && !!productKey && !running;

  return (
    <aside className="cut-inspector">
      <div className="cut-insec-scroll">
        <SourceSection
          datasets={datasets}
          products={products}
          productKey={productKey}
          aois={aois}
          roiPresets={roiPresets}
          roi={roi}
        />
        <SpanSection datasets={datasets} productKey={productKey} />
        <LookSection productIsRgb={productIsRgb} />
        <GradeSection productIsRgb={productIsRgb} />
        <MotionSection pacing={pacing} />
        <AdvancedPanel productIsRgb={productIsRgb} nativeMaxDim={nativeMaxDim} />
        <FrameDataSection productIsRgb={productIsRgb} nativeMaxDim={nativeMaxDim} />
      </div>

      <div className="cut-runrow">
        {submitError ? (
          <p className="error-text cut-submit-err" role="alert">
            {submitError}
          </p>
        ) : null}
        <div className="cut-runrow-btns">
          <button
            type="button"
            className="cut-draft"
            disabled={!canRender}
            title="Quick 480p proof — same pipeline, smaller"
            onClick={() => onRender(true)}
          >
            Draft
          </button>
          <button
            type="button"
            className="cut-render"
            disabled={!canRender}
            onClick={() => onRender(false)}
          >
            {running ? "Rendering…" : "Render"}
          </button>
        </div>
      </div>
    </aside>
  );
}
