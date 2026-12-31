/**
 * Binds the {@link WindParticleLayer} custom layer into the Explore map.
 *
 * Shares the arrow overlay's data source (useWindField). A new field rebuilds the wind
 * texture in place (setWind — no layer churn); the layer is added/removed with the
 * toggle and cleaned up on unmount. Particle count adapts to zoom.
 */
import { useEffect, useRef } from "react";
import { useWindStore } from "../stores/windStore";
import { useMapContext } from "./MapContext";
import { useWindField } from "./useWindField";
import { WindParticleLayer } from "./wind/WindParticleLayer";
import { buildWindTexture } from "./wind/windTexture";

function particleCountForZoom(zoom: number): number {
  return Math.round(Math.min(12000, Math.max(2048, 3000 + (zoom - 6) * 900)));
}

export function WindParticles() {
  const { map, ready } = useMapContext();
  const enabled = useWindStore((s) => s.particlesEnabled);
  const field = useWindField(enabled);
  const layerRef = useRef<WindParticleLayer | null>(null);

  // Add/remove the custom layer with the toggle.
  useEffect(() => {
    if (!map || !ready) return;
    if (!enabled) return;
    const layer = new WindParticleLayer(particleCountForZoom(map.getZoom()));
    map.addLayer(layer);
    layerRef.current = layer;
    const onZoom = () => layer.setNumParticles(particleCountForZoom(map.getZoom()));
    map.on("zoomend", onZoom);
    return () => {
      map.off("zoomend", onZoom);
      try {
        if (map.getLayer(layer.id)) map.removeLayer(layer.id);
      } catch {
        /* map already torn down on view switch */
      }
      layerRef.current = null;
    };
  }, [map, ready, enabled]);

  // Feed the current field to the layer (rebuild the wind texture in place).
  useEffect(() => {
    const layer = layerRef.current;
    if (!layer || !field) return;
    layer.setWind(buildWindTexture(field), [
      field.bbox.west,
      field.bbox.south,
      field.bbox.east,
      field.bbox.north,
    ]);
    map?.triggerRepaint();
  }, [field, map]);

  return null;
}
