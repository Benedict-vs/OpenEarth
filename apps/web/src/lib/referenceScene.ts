/**
 * Pinned-MBMP-reference rules, mirroring the server: `detect.analyze` resolves
 * an explicit reference only among scenes listed within ±130 d of the target's
 * UTC day (exclusive end), and `pick_reference`'s 1-day floor excludes a
 * same-overpass scene — an adjacent tile of the same acquisition images the
 * same plume, so differencing against it would cancel the signal.
 */
const REFERENCE_WINDOW_DAYS = 130;
const REFERENCE_MIN_DAYS = 1;
/** The scene table's ● threshold — the auto picker's `max_cloud`. */
const REFERENCE_CLEAR_PCT = 30;

const DAY_MS = 86_400_000;

/** The scene fields the reference rules need (a subset of `SceneOut`). */
export interface ReferenceSceneInfo {
  scene_id: string;
  time: string;
  cloud_pct: number;
  relative_orbit: number;
  spacecraft: string;
}

export interface ReferenceCheck {
  /** False ⇒ the server would refuse it, or it would cancel the plume. */
  ok: boolean;
  reason: string | null;
  /** Usable, but the run may carry a warning or deserves a look. */
  warnings: string[];
}

/** Signed reference − target offset in days. */
export function referenceDeltaDays(targetTime: string, referenceTime: string): number {
  return (Date.parse(referenceTime) - Date.parse(targetTime)) / DAY_MS;
}

/** MGRS tile from an S2 product id (`…_T39SYC`), or null. Near UTM-zone edges
 *  one acquisition is listed once per overlapping tile — this tells them apart. */
export function mgrsTile(sceneId: string): string | null {
  return /_T(\d{2}[A-Z]{3})$/.exec(sceneId)?.[1] ?? null;
}

export function referenceCheck(
  target: ReferenceSceneInfo,
  candidate: ReferenceSceneInfo,
): ReferenceCheck {
  const refuse = (reason: string): ReferenceCheck => ({ ok: false, reason, warnings: [] });
  if (candidate.scene_id === target.scene_id) return refuse("This is the target scene.");

  const delta = referenceDeltaDays(target.time, candidate.time);
  if (Math.abs(delta) < REFERENCE_MIN_DAYS) {
    return refuse(
      "Same overpass as the target — it images the same plume, so differencing would cancel it.",
    );
  }
  const targetDay = Date.parse(`${target.time.slice(0, 10)}T00:00:00Z`);
  const candidateMs = Date.parse(candidate.time);
  if (
    candidateMs < targetDay - REFERENCE_WINDOW_DAYS * DAY_MS ||
    candidateMs >= targetDay + REFERENCE_WINDOW_DAYS * DAY_MS
  ) {
    return refuse(
      `More than ${REFERENCE_WINDOW_DAYS} days from the target — outside the server's reference search window.`,
    );
  }

  const warnings: string[] = [];
  if (candidate.relative_orbit !== target.relative_orbit) {
    warnings.push(
      `different relative orbit (${candidate.relative_orbit} vs ${target.relative_orbit}): the viewing angle differs, which adds a little noise`,
    );
  }
  if (candidate.spacecraft === "Sentinel-2C" && target.spacecraft !== "Sentinel-2C") {
    // docs/methane_methods.md §8.11
    warnings.push(
      "Sentinel-2C day for a 2A or 2B image: in a small check fewer known plumes were marked this way than against a day of the image's own satellite. That could be chance, but it is why a 2C day is never chosen automatically here",
    );
  } else if (candidate.spacecraft !== target.spacecraft) {
    warnings.push(
      "different spacecraft — S2A/S2B/S2C SWIR responses differ slightly; the auto picker avoids this",
    );
  }
  const [tTile, cTile] = [mgrsTile(target.scene_id), mgrsTile(candidate.scene_id)];
  if (tTile && cTile && tTile !== cTile) {
    warnings.push(`different MGRS tile (${cTile} vs ${tTile}), which adds a little noise`);
  }
  if (candidate.cloud_pct > REFERENCE_CLEAR_PCT) {
    warnings.push(
      `${candidate.cloud_pct.toFixed(0)}% tile cloud (> ${REFERENCE_CLEAR_PCT}%) — check the chip is clear in the RGB`,
    );
  }
  return { ok: true, reason: null, warnings };
}
