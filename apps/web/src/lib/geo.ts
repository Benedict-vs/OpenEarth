/** Small geodetic helpers (pure, no map dependency). */

/** Metres per degree of latitude (WGS84 mean) — good enough for tiny AOIs. */
const M_PER_DEG = 111_320;

export interface Bounds {
  west: number;
  south: number;
  east: number;
  north: number;
}

/**
 * An axis-aligned bbox of ±(`halfPixels` × `scaleM`) around a point — the
 * pixel inspector's mini time-series ROI. Longitude degrees widen by
 * 1/cos(lat) so the box stays roughly square on the ground away from the
 * equator.
 */
export function pointBBox(lon: number, lat: number, scaleM: number, halfPixels = 10): Bounds {
  const halfM = halfPixels * scaleM;
  const dLat = halfM / M_PER_DEG;
  const dLon = halfM / (M_PER_DEG * Math.cos((lat * Math.PI) / 180));
  return { west: lon - dLon, south: lat - dLat, east: lon + dLon, north: lat + dLat };
}

/** Longitude into [−180, 180): the map keeps counting when panned past the seam. */
export function wrapLon(lon: number): number {
  return ((((lon + 180) % 360) + 360) % 360) - 180;
}

/**
 * Map viewport bounds as a bbox the API accepts. A view of 360° or more is the
 * whole globe; one that straddles ±180° is cut at the seam, keeping the side its
 * centre is on (a bbox cannot cross it).
 */
export function viewportBBox(b: Bounds): Bounds {
  const south = Math.max(-90, b.south);
  const north = Math.min(90, b.north);
  if (b.east - b.west >= 360) return { west: -180, south, east: 180, north };
  const centre = (b.west + b.east) / 2;
  const shift = wrapLon(centre) - centre;
  return {
    west: Math.max(-180, b.west + shift),
    south,
    east: Math.min(180, b.east + shift),
    north,
  };
}
