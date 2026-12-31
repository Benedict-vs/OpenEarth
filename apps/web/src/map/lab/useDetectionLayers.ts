import maplibregl from "maplibre-gl";
import { useEffect, useRef, type RefObject } from "react";
import { overlayUrl } from "../../api/methaneQueries";
import type { DetectionDetail } from "../../api/types";
import { toImageCoordinates } from "../../lib/methane";
import { UNEP_OUTLINE_LAYERS } from "../../lib/unep";
import { useMethaneStore } from "../../stores/methaneStore";

const OVERLAY_SRC = "det-overlay";
const MASK_SRC = "det-mask";

/** ΔXCH4 overlay visibility/opacity — paint/layout only, never a re-mint. */
export function useOverlayPaint(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  overlayVisible: boolean,
  overlayOpacity: number,
): void {
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !map.getLayer(`${OVERLAY_SRC}-layer`)) return;
    map.setLayoutProperty(
      `${OVERLAY_SRC}-layer`,
      "visibility",
      overlayVisible ? "visible" : "none",
    );
    map.setPaintProperty(`${OVERLAY_SRC}-layer`, "raster-opacity", overlayOpacity);
  }, [mapRef, ready, overlayVisible, overlayOpacity]);
}

/**
 * The selected detection's ΔXCH4 image, mask outline and wind arrow. They are
 * immutable, so a refetch of the same detection (after Accept, notes, EMIT match …)
 * is a no-op — rebuilding re-downloaded the PNG and snapped the camera back on
 * every Accept.
 */
export function useDetectionLayers(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  detId: string | null,
  detail: DetectionDetail | undefined,
): void {
  const windMarker = useRef<maplibregl.Marker | null>(null);
  /** Detection whose layers are on the map. */
  const renderedDetection = useRef<string | null>(null);

  // The layers go with the map (useLabMap removes it).
  useEffect(
    () => () => {
      renderedDetection.current = null;
    },
    [],
  );

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const wanted = detId && detail ? detId : null;
    if (wanted !== null && renderedDetection.current === wanted) return;
    clearDetectionLayers(map, windMarker);
    renderedDetection.current = null;
    if (!detId || !detail) return;
    renderedDetection.current = detId;

    const coords = toImageCoordinates(detail.overlay_bounds);
    if (coords) {
      const { overlayVisible, overlayOpacity } = useMethaneStore.getState();
      map.addSource(OVERLAY_SRC, { type: "image", url: overlayUrl(detId), coordinates: coords });
      map.addLayer({
        id: `${OVERLAY_SRC}-layer`,
        type: "raster",
        source: OVERLAY_SRC,
        paint: { "raster-opacity": overlayOpacity },
        layout: { visibility: overlayVisible ? "visible" : "none" },
      });
      map.fitBounds([coords[3], coords[1]] as [[number, number], [number, number]], {
        padding: 60,
        duration: 600,
      });
    }

    if (detail.mask_geojson) {
      map.addSource(MASK_SRC, {
        type: "geojson",
        data: detail.mask_geojson as unknown as GeoJSON.GeoJSON,
      });
      map.addLayer({
        id: `${MASK_SRC}-line`,
        type: "line",
        source: MASK_SRC,
        paint: { "line-color": "#facc15", "line-width": 2 },
      });
    }

    // Otherwise the ΔXCH4 image just added covers UNEP's outline.
    for (const layer of UNEP_OUTLINE_LAYERS) if (map.getLayer(layer)) map.moveLayer(layer);

    const from = detail.wind_from_deg;
    if (coords && typeof from === "number") {
      const [tl, , br] = coords;
      const center: [number, number] = [(tl[0] + br[0]) / 2, (tl[1] + br[1]) / 2];
      // Rotation via the Marker option: MapLibre owns the element's `transform`
      // (positioning) and silently overwrote a CSS rotate — every arrow pointed north.
      // It points where the wind blows TOWARD (from + 180°), aligned to the map.
      windMarker.current = new maplibregl.Marker({
        element: windArrowEl(from),
        rotation: from + 180,
        rotationAlignment: "map",
      })
        .setLngLat(center)
        .addTo(map);
    }
  }, [mapRef, ready, detId, detail]);
}

function clearDetectionLayers(
  map: maplibregl.Map,
  windMarker: RefObject<maplibregl.Marker | null>,
) {
  for (const layer of [`${OVERLAY_SRC}-layer`, `${MASK_SRC}-line`]) {
    if (map.getLayer(layer)) map.removeLayer(layer);
  }
  for (const src of [OVERLAY_SRC, MASK_SRC]) {
    if (map.getSource(src)) map.removeSource(src);
  }
  windMarker.current?.remove();
  windMarker.current = null;
}

function windArrowEl(fromDeg: number): HTMLElement {
  const el = document.createElement("div");
  el.className = "wind-arrow";
  el.title = `Wind from ${Math.round(fromDeg)}°`;
  el.textContent = "↑"; // rotated by the Marker (see the render effect)
  return el;
}
