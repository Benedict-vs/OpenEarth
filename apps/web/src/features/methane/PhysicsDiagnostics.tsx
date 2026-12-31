import type { DetectionDetail } from "../../api/types";
import { pctFraction } from "../../lib/methane";
import { FLAG_HINTS } from "../../lib/qcFlags";

/** Phase 9 flare-state callout: shown when a lit flare (NHI hot pixel) was found in
 * the target or reference. A lit→unlit transition between the two scenes can mimic a
 * plume at the stack; the hot pixels are excluded from the retrieval and the mask. */
export function FlareState({ detail }: { detail: DetectionDetail }) {
  const litTarget = detail.flags.includes("flare_lit_target");
  const litReference = detail.flags.includes("flare_lit_reference");
  if (!litTarget && !litReference) return null;

  const result = (detail.result ?? {}) as Record<string, unknown>;
  const nHotTarget = typeof result.n_hot_target === "number" ? result.n_hot_target : 0;
  const nHotReference = typeof result.n_hot_reference === "number" ? result.n_hot_reference : 0;

  const where =
    litTarget && litReference ? "target and reference" : litTarget ? "target" : "reference";
  const counts = [
    litTarget ? `${nHotTarget} px target` : null,
    litReference ? `${nHotReference} px reference` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <p className="flare-state" title="NHI hot pixels are excluded from the calibration and mask">
      🔥 Flare lit in {where} ({counts}) — a lit→unlit transition can mimic a plume at the stack;
      the hot pixels are excluded from the retrieval.
    </p>
  );
}

export function FlagHints({ flags }: { flags: string[] }) {
  const shown = flags.filter((f) => f !== "no_plume");
  if (!shown.length) return null;
  return (
    <div className="flag-hints">
      {shown.map((f) => (
        <span key={f} className="flag-hint" title={FLAG_HINTS[f] ?? "QC flag"}>
          {f}
        </span>
      ))}
    </div>
  );
}

/** Phase 7 inversion/mask diagnostics: QC-flag hints, in-mask LUT-range clipping,
 * and the mask's k-sensitivity (fixes 2, 3, 4). */
export function PhysicsDiagnostics({ detail }: { detail: DetectionDetail }) {
  const result = (detail.result ?? {}) as Record<string, unknown>;
  const clip = (result.clip_fractions ?? {}) as Record<string, number>;
  const byK = (result.mask_npx_by_k ?? {}) as Record<string, number>;
  // Sort by numeric k — JS iterates integer-like object keys ("2") before "1.5".
  const kEntries = Object.entries(byK).sort((a, b) => Number(a[0]) - Number(b[0]));
  const hasClip = Object.keys(clip).length > 0;

  if (!detail.flags.length && !hasClip && !kEntries.length) return null;
  return (
    <div className="diagnostics">
      <FlagHints flags={detail.flags} />
      {hasClip || kEntries.length ? (
        <table className="numbers-table diag-table">
          <tbody>
            {hasClip ? (
              <tr>
                <th title="Fraction of masked pixels at the top / bottom of the reporting-LUT ΔΩ range (per pass)">
                  Inversion range hi/lo
                </th>
                <td>
                  target {pctFraction(clip.target_hi)} / {pctFraction(clip.target_lo)}
                  {detail.method === "mbmp"
                    ? ` · ref ${pctFraction(clip.ref_hi)} / ${pctFraction(clip.ref_lo)}`
                    : ""}
                </td>
              </tr>
            ) : null}
            {kEntries.length ? (
              <tr>
                <th title="Plume pixel count at each k in the Monte-Carlo threshold sweep — a large swing means an unstable mask">
                  Mask npx by k
                </th>
                <td>{kEntries.map(([k, n]) => `k${k}:${n}`).join("  ")}</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}
