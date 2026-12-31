import { useState } from "react";
import type { AnalyzeRequest, DetectionDetail } from "../../api/types";
import { describeApiError } from "../../lib/apiError";
import { useMethaneStore } from "../../stores/methaneStore";
import { useStartAnalysis } from "./useStartAnalysis";

interface ReferenceMemberView {
  scene_id: string;
  days_from_target: number;
  amf: number;
}

/**
 * The MBMP reference block: single scene id, or the composite's medianed members
 * (date, Δt, AMF). When the reference itself is contaminated, a single-mode run
 * offers "Retry with composite reference"; a composite that is *still*
 * contaminated escalates the hint to "treat this source as continuously emitting".
 */
export function ReferenceBlock({ detail }: { detail: DetectionDetail }) {
  const startAnalysis = useStartAnalysis();
  const running = useMethaneStore((s) => s.job?.status === "running");
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);

  if (detail.method !== "mbmp" || !detail.reference_scene_id) return null;

  const result = (detail.result ?? {}) as Record<string, unknown>;
  const refMode = result.reference_mode === "composite" ? "composite" : "single";
  const members = (result.reference_members ?? []) as ReferenceMemberView[];
  const contaminated = detail.flags.includes("possible_reference_contamination");
  // The run already asked for the composite and had too few scenes: a retry would end the same.
  const compositeUnavailable = detail.flags.includes("composite_reference_unavailable");
  // The stored request params say whether the user pinned the reference.
  const pinned = typeof (detail.params ?? {}).reference_scene_id === "string";

  const retryComposite = async () => {
    const p = (detail.params ?? {}) as Record<string, unknown>;
    setRetrying(true);
    setRetryError(null);
    const body: AnalyzeRequest = {
      site_id: (p.site_id as number | null) ?? null,
      roi: (p.roi as AnalyzeRequest["roi"]) ?? null,
      target_scene_id: detail.scene_id,
      method: "mbmp",
      reference_mode: "composite", // escalate single → composite (drop the pinned ref)
      k_sigma: (p.k_sigma as number) ?? 2,
      min_area_px: (p.min_area_px as number) ?? 5,
      seed: (p.seed as number) ?? 0,
      source_lonlat: (p.source_lonlat as AnalyzeRequest["source_lonlat"]) ?? null,
    };
    try {
      await startAnalysis(body, "Retry (composite)…", () => setRetrying(false));
    } catch (err) {
      setRetryError(describeApiError(err));
      setRetrying(false);
    }
  };

  return (
    <div className="reference-block">
      <h4>Reference</h4>
      {refMode === "composite" ? (
        <>
          <p className="muted small">Composite — median of {members.length} same-orbit scenes.</p>
          <table className="numbers-table diag-table">
            <tbody>
              {members.map((m) => (
                <tr key={m.scene_id}>
                  <th title={m.scene_id}>{m.scene_id.slice(0, 8)}</th>
                  <td>
                    Δt {m.days_from_target >= 0 ? "+" : ""}
                    {Math.round(m.days_from_target)} d · AMF {m.amf.toFixed(3)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : (
        <p className="muted small">
          Single scene ({pinned ? "pinned" : "auto-selected"}): {detail.reference_scene_id}
        </p>
      )}
      {contaminated ? (
        <div className="contamination-hint">
          {refMode === "composite" ? (
            <p className="muted small">
              Even a {members.length}-scene composite reference shows an enhancement — treat this
              source as continuously emitting; MBSP is the honest mode here.
            </p>
          ) : (
            <>
              <p className="muted small">
                The reference itself shows an enhancement at the source (or, without a source point,
                at the reported plume) — a recurrent emitter may have no plume-free single
                reference.
              </p>
              {compositeUnavailable ? null : (
                <button className="mini" disabled={retrying || running} onClick={retryComposite}>
                  {retrying ? "Retrying…" : "Retry with composite reference"}
                </button>
              )}
              {retryError ? <p className="error-text">{retryError}</p> : null}
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
