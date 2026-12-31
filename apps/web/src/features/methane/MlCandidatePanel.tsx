import type { DetectionDetail } from "../../api/types";
import { ML_Q_CAPTION, disagreementBadge, mlDetectionNumbers } from "../../lib/methane";
import { NumbersTable } from "./NumbersTable";

/** Fixed caption — the ML tier is a candidate ranker, never an autonomous detector. */
const ML_REVIEW_CAPTION = "ML candidate — requires review; not an autonomous detection.";

/** ML-candidate body: the review caption, model provenance, and single-pass numbers. */
export function MlCandidatePanel({ detail }: { detail: DetectionDetail }) {
  const result = (detail.result ?? {}) as Record<string, unknown>;
  const modelVersion = typeof result.model_version === "string" ? result.model_version : "—";
  // Read-derived typed field (fix 8) — correct for old rows too; not result.disagreement.
  const disagreement = disagreementBadge(detail.physics_agreement);

  return (
    <>
      <div className="ml-candidate-banner">
        <span className="ml-badge">ML</span>
        <span>{ML_REVIEW_CAPTION}</span>
      </div>
      <div className="ml-chip-row">
        <span className="model-chip" title="Serving model version">
          {modelVersion}
        </span>
        {detail.score != null ? (
          <span className="score-tag" title="Max candidate probability">
            score {detail.score.toFixed(2)}
          </span>
        ) : null}
        {disagreement ? (
          <span className={disagreement.className} title="Physics vs ML agreement">
            {disagreement.label}
          </span>
        ) : null}
      </div>
      <NumbersTable rows={mlDetectionNumbers(detail)} />
      <p className="muted ml-q-note">{ML_Q_CAPTION}</p>
    </>
  );
}
