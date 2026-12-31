import type maplibregl from "maplibre-gl";
import { useEffect, type RefObject } from "react";
import { wrapLon } from "../../lib/geo";

/**
 * While `active`, the next map click is handed to `onPick` (a stable function) and
 * the cursor is a crosshair.
 */
export function useMapPick(
  mapRef: RefObject<maplibregl.Map | null>,
  active: boolean,
  onPick: (point: { lat: number; lon: number }) => void,
): void {
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !active) return;
    const canvas = map.getCanvas();
    canvas.style.cursor = "crosshair";
    const onClick = (e: maplibregl.MapMouseEvent) =>
      onPick({ lat: e.lngLat.lat, lon: wrapLon(e.lngLat.lng) });
    map.once("click", onClick);
    return () => {
      map.off("click", onClick);
      canvas.style.cursor = "";
    };
  }, [mapRef, active, onPick]);
}
