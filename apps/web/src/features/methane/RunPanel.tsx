import { useState } from "react";
import { useSiteNoiseFloor } from "../../api/methaneQueries";
import type { AnalyzeRequest } from "../../api/types";
import { analysisAreaToBBox } from "../../lib/analysisArea";
import { describeApiError } from "../../lib/apiError";
import { NOISE_FLOOR_TOOLTIP, formatFloorTh } from "../../lib/methane";
import { isIntInRange, parseNumberInput } from "../../lib/numberInput";
import { referenceDeltaDays } from "../../lib/referenceScene";
import { useMethaneStore } from "../../stores/methaneStore";
import { AnalysisAreaControls } from "./AnalysisAreaControls";
import { MlScanAction } from "./MlScanAction";
import { useStartAnalysis } from "./useStartAnalysis";

/** One-line method digests (full theory in docs/methane_methods.md §1). */
const METHOD_TIPS = {
  mbmp: "MBMP: target-scene SWIR signal minus a clear reference pass — cancels static surface structure. Best default; needs a plume-free reference.",
  mbsp: "MBSP: single scene, B12 vs B11 only — no reference needed, but bright/dark terrain can mimic plumes. Reliable mainly over uniform arid surfaces.",
} as const;

export function RunPanel() {
  const startAnalysis = useStartAnalysis();
  const site = useMethaneStore((s) => s.selectedSite);
  const target = useMethaneStore((s) => s.targetSceneId);
  const targetTime = useMethaneStore((s) => s.targetSceneTime);
  const reference = useMethaneStore((s) => s.referenceSceneId);
  const referenceTime = useMethaneStore((s) => s.referenceSceneTime);
  const setReference = useMethaneStore((s) => s.setReference);
  const params = useMethaneStore((s) => s.params);
  const setParams = useMethaneStore((s) => s.setParams);
  const job = useMethaneStore((s) => s.job);
  const setJob = useMethaneStore((s) => s.setJob);
  const area = useMethaneStore((s) => s.analysisArea);
  const sourcePoint = useMethaneStore((s) => s.sourcePoint);
  const floor = useSiteNoiseFloor(site?.id ?? null);

  // Closes the gap until the POST returns, in which a second click started a second job.
  const [submitting, setSubmitting] = useState(false);
  const running = submitting || job?.status === "running";
  // Blank/invalid number boxes block the run here instead of reaching the API as
  // 0 (→ 422, previously swallowed) or a negative seed (→ fails after the EE work).
  const paramsError = !isIntInRange(params.minAreaPx, 1)
    ? "Min area must be a whole number ≥ 1."
    : !isIntInRange(params.seed, 0)
      ? "Seed must be a whole number ≥ 0."
      : null;

  const run = async () => {
    if (!site || !target || !area || running || paramsError) return;
    const body: AnalyzeRequest = {
      site_id: site.id,
      roi: analysisAreaToBBox(area),
      target_scene_id: target,
      method: params.method,
      // Composite reference is an MBMP-only option; MBSP has no reference pass.
      reference_mode: params.method === "mbmp" ? params.referenceMode : "single",
      // The store clears the pin on composite, so this never trips the API's 422.
      reference_scene_id:
        params.method === "mbmp" && params.referenceMode === "single" && reference !== "auto"
          ? reference
          : null,
      k_sigma: params.kSigma,
      min_area_px: params.minAreaPx,
      seed: params.seed,
      // Anchors plume selection to a known emitter; unset → the strongest blob in the chip.
      source_lonlat: sourcePoint ? [sourcePoint.lon, sourcePoint.lat] : null,
    };
    setSubmitting(true);
    try {
      await startAnalysis(body, "Queued");
    } catch (err) {
      const detail = describeApiError(err);
      setJob({ jobId: "", step: 0, total: 7, message: detail, status: "error", detail });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="run-panel">
      <div className="run-controls">
        <div className="method-toggle">
          {(["mbmp", "mbsp"] as const).map((m) => (
            <button
              key={m}
              className={params.method === m ? "toggle active" : "toggle"}
              title={METHOD_TIPS[m]}
              onClick={() => setParams({ method: m })}
            >
              {m.toUpperCase()}
            </button>
          ))}
        </div>
        <p className="muted method-note">{METHOD_TIPS[params.method]}</p>
        {params.method === "mbmp" ? (
          <fieldset className="reference-mode">
            <legend>Reference</legend>
            <label>
              <input
                type="radio"
                name="reference-mode"
                checked={params.referenceMode === "single"}
                onChange={() => setParams({ referenceMode: "single" })}
              />
              Single scene
            </label>
            <label>
              <input
                type="radio"
                name="reference-mode"
                checked={params.referenceMode === "composite"}
                onChange={() => setParams({ referenceMode: "composite" })}
              />
              Composite — median of up to 5 same-orbit scenes
            </label>
            {params.referenceMode === "composite" ? (
              <p className="muted small">
                Quieter background for recurrent emitters: an intermittent plume must appear in half
                the scenes to contaminate it. Combining days was not shown to find more plumes.
              </p>
            ) : reference === "auto" ? (
              <p className="muted small">
                Auto: the nearest clear pass, preferring the same orbit and spacecraft. To choose
                one yourself, click its ● in the Scenes table.
              </p>
            ) : (
              <p className="small ref-pinned-note">
                Pinned: <b>{referenceTime?.slice(0, 10) ?? reference}</b>
                {targetTime && referenceTime
                  ? ` (${formatDeltaDays(referenceDeltaDays(targetTime, referenceTime))} from target)`
                  : ""}{" "}
                <button className="link-button" onClick={() => setReference("auto")}>
                  use auto
                </button>
              </p>
            )}
          </fieldset>
        ) : null}
        {floor.data?.floor_kg_h != null ? (
          <p className="muted floor-context" title={NOISE_FLOOR_TOOLTIP}>
            Site noise floor: {formatFloorTh(floor.data.floor_kg_h)} ({floor.data.floor_source}
            {floor.data.detect_rate != null && floor.data.n_pairs != null
              ? ` · ${Math.round(floor.data.detect_rate * 100)}% of ${floor.data.n_pairs} plume-free pairs "detected"`
              : ""}
            )
          </p>
        ) : null}
        <label
          className="slider-row"
          title="Detection threshold in robust standard deviations of the ΔXCH4 field — higher k is stricter: fewer false positives, but weaker plumes are missed"
        >
          k·σ: <b>{params.kSigma.toFixed(2)}</b>
          <input
            type="range"
            min={1}
            max={3}
            step={0.25}
            value={params.kSigma}
            onChange={(e) => setParams({ kSigma: Number(e.target.value) })}
          />
        </label>
        <label
          className="num-row"
          title="Smallest connected group of 20 m pixels kept as a plume candidate — raises the bar against single-pixel noise"
        >
          Min area (px)
          <input
            type="number"
            min={1}
            step={1}
            value={Number.isNaN(params.minAreaPx) ? "" : params.minAreaPx}
            onChange={(e) => setParams({ minAreaPx: parseNumberInput(e.target.value) })}
          />
        </label>
        <label
          className="num-row"
          title="Random seed for the emission-rate Monte Carlo — the same seed reproduces the same Q ± σ"
        >
          Seed
          <input
            type="number"
            min={0}
            step={1}
            value={Number.isNaN(params.seed) ? "" : params.seed}
            onChange={(e) => setParams({ seed: parseNumberInput(e.target.value) })}
          />
        </label>
      </div>

      <AnalysisAreaControls />

      {paramsError ? <p className="error-text">{paramsError}</p> : null}
      <button
        className="primary run-button"
        disabled={!site || !target || !area || running || paramsError !== null}
        onClick={run}
      >
        {running ? "Running…" : "Run analysis"}
      </button>

      {job ? (
        <div className={`run-progress ${job.status}`}>
          <div className="progress-bar">
            <div className="progress-fill" style={{ width: `${(job.step / job.total) * 100}%` }} />
          </div>
          <span className="progress-label">
            {job.status === "error"
              ? `Error: ${job.detail}`
              : `${job.step}/${job.total} · ${job.message ?? ""}`}
          </span>
        </div>
      ) : null}

      <MlScanAction />
    </div>
  );
}

function formatDeltaDays(days: number): string {
  const rounded = Math.round(days);
  return `${rounded >= 0 ? "+" : "−"}${Math.abs(rounded)} d`;
}
