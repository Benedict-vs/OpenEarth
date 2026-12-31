import maplibregl from "maplibre-gl";
import { useEffect, useRef, type RefObject } from "react";

/** The source point as a ringed dot — a DOM marker, so it stays above every layer. */
export function useSourceMarker(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  sourcePoint: { lat: number; lon: number } | null,
): void {
  const sourceMarker = useRef<maplibregl.Marker | null>(null);

  useEffect(() => {
    const map = mapRef.current;
    sourceMarker.current?.remove();
    sourceMarker.current = null;
    if (!map || !ready || !sourcePoint) return;
    const el = document.createElement("div");
    el.className = "source-marker";
    el.title = `Source ${sourcePoint.lat.toFixed(4)}°, ${sourcePoint.lon.toFixed(4)}°`;
    sourceMarker.current = new maplibregl.Marker({ element: el })
      .setLngLat([sourcePoint.lon, sourcePoint.lat])
      .addTo(map);
  }, [mapRef, ready, sourcePoint]);
}
