import { useQuery } from "@tanstack/react-query";
import type maplibregl from "maplibre-gl";
import { useEffect, useState } from "react";
import { fetchWindField } from "../api/queries";
import type { WindField } from "../api/types";
import type { Bounds } from "../lib/geo";
import { useDateStore } from "../stores/dateStore";
import { useMapContext } from "./MapContext";

/** Viewport bounds rounded to 2 dp and clamped to the valid lon/lat domain.
 *  Returns null for a degenerate/antimeridian-crossing view (skip the fetch). */
function viewportBounds(map: maplibregl.Map): Bounds | null {
  const b = map.getBounds();
  const r2 = (x: number) => Math.round(x * 100) / 100;
  const west = r2(Math.max(-180, b.getWest()));
  const south = r2(Math.max(-90, b.getSouth()));
  const east = r2(Math.min(180, b.getEast()));
  const north = r2(Math.min(90, b.getNorth()));
  if (east <= west || north <= south) return null;
  return { west, south, east, north };
}

function sameBounds(a: Bounds | null, b: Bounds): boolean {
  return (
    a !== null &&
    a.west === b.west &&
    a.south === b.south &&
    a.east === b.east &&
    a.north === b.north
  );
}

/**
 * The ERA5 field over the viewport at 12:00 UTC on the active date, or null while
 * disabled or loading. The query is keyed on the bounds rounded to 2 dp, so
 * sub-degree jitter doesn't refetch, and the arrows and the particles share one
 * request: both renderings show the *same* field.
 */
export function useWindField(enabled: boolean): WindField | null {
  const { map, ready } = useMapContext();
  const center = useDateStore((s) => s.window.center);
  const timeIso = `${center}T12:00:00Z`;
  const [bounds, setBounds] = useState<Bounds | null>(null);

  // Follow the viewport: refetch when the 2 dp bounds actually change.
  useEffect(() => {
    if (!map || !ready) return;
    const update = () => {
      const next = viewportBounds(map);
      if (next) setBounds((prev) => (sameBounds(prev, next) ? prev : next));
    };
    update();
    map.on("moveend", update);
    return () => {
      map.off("moveend", update);
    };
  }, [map, ready]);

  const query = useQuery({
    queryKey: ["wind-field", bounds, timeIso],
    queryFn: () => fetchWindField({ ...bounds!, time: timeIso, nx: 24 }),
    enabled: enabled && bounds !== null,
    staleTime: 5 * 60_000,
  });

  return enabled ? (query.data ?? null) : null;
}
