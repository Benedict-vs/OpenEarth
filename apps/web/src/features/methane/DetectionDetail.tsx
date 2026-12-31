import {
  useDetectionDetail,
  usePatchDetection,
  useValidateDetection,
} from "../../api/methaneQueries";
import type { MethaneHistogram } from "../../api/types";
import { describeApiError } from "../../lib/apiError";
import {
  NOISE_FLOOR_TOOLTIP,
  detectionNumbers,
  formatFloorTh,
  verdictBadge,
  visibleFromRows,
} from "../../lib/methane";
import { useMethaneStore } from "../../stores/methaneStore";
import { EmitSection } from "./EmitSection";
import { McHistogram } from "./McHistogram";
import { MlCandidatePanel } from "./MlCandidatePanel";
import { NotesEditor } from "./NotesEditor";
import { NumbersTable } from "./NumbersTable";
import { FlagHints, FlareState, PhysicsDiagnostics } from "./PhysicsDiagnostics";
import { ReferenceBlock } from "./ReferenceBlock";
import { UnepSection } from "./UnepSection";
import { ValidationPanel } from "./ValidationPanel";

export function DetectionDetail() {
  const detId = useMethaneStore((s) => s.selectedDetectionId);
  const { data: detail } = useDetectionDetail(detId);
  const patch = usePatchDetection();
  const validate = useValidateDetection();
  // The hook outlives a change of detection; its state belongs to the one it was started for.
  const validatingThis = validate.variables === detId;

  if (!detId || !detail) return <p className="muted">Run or pick a detection to see details.</p>;

  const result = (detail.result ?? {}) as Record<string, unknown>;
  const histogram = result.histogram as MethaneHistogram | undefined;
  const noPlume = detail.flags.includes("no_plume");
  const isMl = detail.source === "ml";
  const verdict = detail.validation?.verdict as string | undefined;
  const badge = verdictBadge(verdict);

  const setStatus = (status: "accepted" | "rejected" | "candidate") =>
    patch.mutate({ id: detId, body: { status } });

  return (
    <div className="detection-detail">
      <div className="detail-head">
        <div>
          <div className="detail-date">{detail.scene_time_utc.slice(0, 10)}</div>
          <div className="muted">
            {detail.method.toUpperCase()} · {detail.scene_id}
          </div>
        </div>
        <span className={`status-chip ${detail.status}`}>{detail.status}</span>
      </div>

      {detail.noise_floor_kg_h != null && detail.q_kg_h != null ? (
        <p
          className={`floor-note${detail.below_noise_floor ? " below" : ""}`}
          title={NOISE_FLOOR_TOOLTIP}
        >
          Noise floor ({detail.floor_source}): {formatFloorTh(detail.noise_floor_kg_h)} —{" "}
          {detail.below_noise_floor ? "Q is at or below it" : "Q is above it"}
        </p>
      ) : null}

      {isMl ? (
        <MlCandidatePanel detail={detail} />
      ) : noPlume ? (
        <>
          <p className="muted no-plume">No plume detected above the kσ threshold at this scene.</p>
          <NumbersTable rows={visibleFromRows(detail)} />
          <FlagHints flags={detail.flags} />
        </>
      ) : (
        <>
          <NumbersTable rows={detectionNumbers(detail)} />
          <div className="hist-block">
            <h4>Monte-Carlo Q</h4>
            <McHistogram histogram={histogram} />
          </div>
          <FlareState detail={detail} />
          <PhysicsDiagnostics detail={detail} />
        </>
      )}

      {!isMl ? <ReferenceBlock key={`reference-${detId}`} detail={detail} /> : null}

      <div className="review-row">
        <button
          className="primary"
          onClick={() => setStatus("accepted")}
          disabled={patch.isPending}
        >
          Accept
        </button>
        <button className="ghost" onClick={() => setStatus("rejected")} disabled={patch.isPending}>
          Reject
        </button>
      </div>

      {/* Keyed by detection: a draft or an error never follows you to the next one. */}
      <NotesEditor key={`notes-${detId}`} detId={detId} saved={detail.notes ?? null} />

      <div className="validate-row">
        <span className={badge.className}>{badge.label}</span>
        <button
          className="mini"
          onClick={() => validate.mutate(detId)}
          disabled={validate.isPending && validatingThis}
        >
          {validate.isPending && validatingThis ? "Matching…" : "Validate"}
        </button>
        {/* "Contradicted" is a human verdict only (never automatic); it survives re-validation. */}
        <button
          className="mini"
          title={
            verdict === "contradicted"
              ? "Clear the human 'contradicted' verdict"
              : "Reference data contradicts this detection (human verdict)"
          }
          onClick={() =>
            patch.mutate({
              id: detId,
              body: { verdict: verdict === "contradicted" ? null : "contradicted" },
            })
          }
          disabled={patch.isPending}
        >
          {verdict === "contradicted" ? "Clear contradicted" : "Mark contradicted"}
        </button>
      </div>
      {validate.isError && validatingThis ? (
        <p className="error-text">{describeApiError(validate.error)}</p>
      ) : null}

      <ValidationPanel />

      <UnepSection detId={detId} detail={detail} />

      <EmitSection key={`emit-${detId}`} detId={detId} detail={detail} />
    </div>
  );
}
