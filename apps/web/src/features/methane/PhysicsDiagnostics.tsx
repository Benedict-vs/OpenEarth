import type { DetectionDetail } from "../../api/types";
import { pctFraction } from "../../lib/methane";

/** Phase 7 inversion/mask diagnostics: in-mask LUT-range clipping and the mask's
 * k-sensitivity (fixes 2, 3, 4). */
export function PhysicsDiagnostics({ detail }: { detail: DetectionDetail }) {
  const result = (detail.result ?? {}) as Record<string, unknown>;
  const clip = (result.clip_fractions ?? {}) as Record<string, number>;
  const byK = (result.mask_npx_by_k ?? {}) as Record<string, number>;
  // Sort by numeric k — JS iterates integer-like object keys ("2") before "1.5".
  const kEntries = Object.entries(byK).sort((a, b) => Number(a[0]) - Number(b[0]));
  const hasClip = Object.keys(clip).length > 0;

  // At a known source the rate comes from one cleaned signal, so there is no second image to clip.
  const twoPasses = detail.method === "mbmp" && result.mask_domain !== "source_signal";

  if (!hasClip && !kEntries.length) return null;
  return (
    <div className="diagnostics">
      <table className="numbers-table diag-table">
        <tbody>
          {hasClip ? (
            <tr>
              <th title="Fraction of masked pixels at the top / bottom of the reporting-LUT ΔΩ range (per pass)">
                Inversion range hi/lo
              </th>
              <td>
                target {pctFraction(clip.target_hi)} / {pctFraction(clip.target_lo)}
                {twoPasses
                  ? ` · ref ${pctFraction(clip.ref_hi)} / ${pctFraction(clip.ref_lo)}`
                  : ""}
              </td>
            </tr>
          ) : null}
          {kEntries.length ? (
            <tr>
              <th title="Plume pixel count at each threshold k of the Monte-Carlo sweep">
                Mask npx by k
              </th>
              <td>{kEntries.map(([k, n]) => `k${k}:${n}`).join("  ")}</td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  );
}
