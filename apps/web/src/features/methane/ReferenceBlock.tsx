import type { DetectionDetail } from "../../api/types";

interface ReferenceMemberView {
  scene_id: string;
  days_from_target: number;
  amf: number;
}

/** The MBMP reference: one scene id, or the composite's medianed members (date, Δt, AMF), and
 * the days that were looked at and left out. */
export function ReferenceBlock({ detail }: { detail: DetectionDetail }) {
  if (detail.method !== "mbmp" || !detail.reference_scene_id) return null;

  const result = (detail.result ?? {}) as Record<string, unknown>;
  const refMode = result.reference_mode === "composite" ? "composite" : "single";
  const members = (result.reference_members ?? []) as ReferenceMemberView[];
  const leftOut = (result.skipped_references ?? []) as { scene_id: string }[];
  // The stored request params say whether the user pinned the reference.
  const pinned = typeof (detail.params ?? {}).reference_scene_id === "string";

  const satellite = result.reference_spacecraft; // not stored before ALGO 18
  const otherSatellite =
    typeof satellite === "string" && satellite !== result.spacecraft ? satellite : null;
  const elsewhere = [
    result.reference_other_orbit === true ? "orbit" : null,
    result.reference_other_tile === true ? "tile" : null,
  ].filter(Boolean);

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
      {leftOut.length ? (
        <p className="muted small">
          Left out, because clouded, changed or incomplete here:{" "}
          {leftOut.map((s) => s.scene_id.slice(0, 8)).join(", ")}
        </p>
      ) : null}
      {otherSatellite ? (
        <p className="muted small">
          Taken by {otherSatellite}, not by the target&apos;s satellite. Their bands differ a
          little, which can add noise.
        </p>
      ) : null}
      {elsewhere.length ? (
        <p className="muted small">
          From another {elsewhere.join(" and ")} than the target, which adds a little noise.
        </p>
      ) : null}
    </div>
  );
}
