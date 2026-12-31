import { useUnepComparison } from "../../api/methaneQueries";
import type { DetectionDetail } from "../../api/types";
import { describeApiError } from "../../lib/apiError";
import { comparisonRows, comparisonVerdict, noPlumeText } from "../../lib/unep";
import { useMethaneStore } from "../../stores/methaneStore";
import { UnepAttribution } from "./UnepAttribution";

/** What UNEP published for the same image. A comparison only: it changes nothing of ours. */
export function UnepSection({ detId, detail }: { detId: string; detail: DetectionDetail }) {
  const enabled = useMethaneStore((s) => s.unepEnabled);
  const setEnabled = useMethaneStore((s) => s.setUnep);
  const { data, isLoading, isError, error } = useUnepComparison(detId, enabled);

  return (
    <div className="emit-section" data-testid="unep-section">
      <div className="emit-head">
        <h4>UNEP, same image</h4>
        {!enabled ? (
          <button className="mini" onClick={() => setEnabled(true)}>
            Compare
          </button>
        ) : null}
      </div>
      {!enabled ? (
        <p className="muted emit-note">
          Look up whether UNEP published a plume for this image. Downloads UNEP's table (6 MB) once.
        </p>
      ) : isLoading ? (
        <p className="muted emit-note">Loading…</p>
      ) : isError ? (
        <p className="error-text">{describeApiError(error)}</p>
      ) : data ? (
        <>
          {data.plumes.length === 0 ? (
            <p className="muted emit-note">{noPlumeText(data, detail.scene_time_utc)}</p>
          ) : (
            data.plumes.map((plume) => (
              <div key={plume.plume_id}>
                <p className="emit-note">{comparisonVerdict(plume)}</p>
                <table className="numbers-table">
                  <tbody>
                    {comparisonRows(plume, detail).map((row) => (
                      <tr key={row.label}>
                        <th>{row.label}</th>
                        <td>{row.value}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))
          )}
          {data.plumes.length > 0 ? (
            <p className="muted emit-note">
              UNEP analysed the same image, so this is a comparison and not independent evidence.
            </p>
          ) : null}
          <p className="muted emit-note">
            <UnepAttribution />
          </p>
        </>
      ) : null}
    </div>
  );
}
