import { useSiteNoiseFloor } from "../../api/methaneQueries";
import type { AnalyzeRequest } from "../../api/types";
import { analysisAreaToBBox } from "../../lib/analysisArea";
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
  const area = useMethaneStore((s) => s.analysisArea);
  const sourcePoint = useMethaneStore((s) => s.sourcePoint);
  // Composite reference is an MBMP-only option; MBSP has no reference pass.
  const referenceMode = params.method === "mbmp" ? params.referenceMode : "single";
  const floor = useSiteNoiseFloor(site?.id ?? null, referenceMode);

  const running = job?.status === "running";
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
      reference_mode: referenceMode,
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
    await startAnalysis(body, "Queued").catch(() => undefined); // shown in the job line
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
                checked={params.referenceMode === "composite"}
                onChange={() => setParams({ referenceMode: "composite" })}
              />
              Composite — median of up to 5 same-orbit scenes
            </label>
            <label>
              <input
                type="radio"
                name="reference-mode"
                checked={params.referenceMode === "single"}
                onChange={() => setParams({ referenceMode: "single" })}
              />
              Single scene
            </label>
            {params.referenceMode === "composite" ? (
              <p className="muted small">
                Automatic choice. In an earlier test, before the source test was added, it found a
                third more plumes than a single scene, with about as many false hits. Scenes that
                are clouded or look different from the target are left out; if fewer than three
                remain, a single scene is used. Away from a source point, or without one, changed
                ground can still give a very high false rate. A run takes three to four times as
                long.
              </p>
            ) : reference === "auto" ? (
              <p className="muted small">
                The nearest clear pass, preferring the same orbit and spacecraft. To choose one
                yourself, click its ● in the Scenes table.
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
            Site noise floor: {formatFloorTh(floor.data.floor_kg_h)} (
            {floor.data.detect_rate != null && floor.data.n_pairs != null
              ? `median of the ${Math.round(floor.data.detect_rate * floor.data.n_pairs)} of ${floor.data.n_pairs} plume-free scenes here that "detected" something`
              : "all sites together"}
            )
          </p>
        ) : null}
        <label
          className="slider-row"
          title="Detection threshold in robust standard deviations of the ΔXCH4 field — higher k is stricter: fewer false positives, but weaker plumes are missed. At a source point it mainly sets how far the outline reaches, not whether there is a plume"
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
