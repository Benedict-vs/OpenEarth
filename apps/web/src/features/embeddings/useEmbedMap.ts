import maplibregl from "maplibre-gl";
import { useEffect, useRef, useState } from "react";
import type { EmbeddingTile } from "../../api/types";
import { wrapLon } from "../../lib/geo";
import { BASEMAP_STYLES, DEFAULT_BASEMAP } from "../../map/basemap";

export const ATTRIBUTION =
  "The AlphaEarth Foundations Satellite Embedding dataset is produced by Google and Google DeepMind.";
const LAYER_SRC = "embed-src";

export type Seed = { lat: number; lon: number };

/**
 * The Explorer's own map (Compare/Lab precedent). One raster source holds the
 * active layer; re-mints swap URLs via setTiles (no-refetch rule).
 */
export function useEmbedMap(
  tile: EmbeddingTile | null,
  /** The seed to mark, or null when the mode has none. */
  shownSeed: Seed | null,
  onClick: (point: Seed) => void,
) {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const markerRef = useRef<maplibregl.Marker | null>(null);
  const onClickRef = useRef(onClick);
  // State, not a ref: a tile minted before the style loads is drawn once it has.
  const [ready, setReady] = useState(false);

  useEffect(() => {
    onClickRef.current = onClick;
  }, [onClick]);

  // Create the map once (Heidelberg — the exit-gate demo: river vs forest vs urban).
  useEffect(() => {
    const map = new maplibregl.Map({
      container: containerRef.current!,
      style: BASEMAP_STYLES[DEFAULT_BASEMAP],
      center: [8.68, 49.41],
      zoom: 11,
      attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-left");
    mapRef.current = map;
    map.on("load", () => setReady(true));
    map.on("click", (e) => {
      onClickRef.current({ lat: e.lngLat.lat, lon: wrapLon(e.lngLat.lng) });
    });
    return () => {
      setReady(false);
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Bind the active tile to one raster source (create once, setTiles on re-mint).
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !tile) return;
    const existing = map.getSource(LAYER_SRC) as maplibregl.RasterTileSource | undefined;
    if (existing) {
      existing.setTiles([tile.tile_url]);
    } else {
      map.addSource(LAYER_SRC, {
        type: "raster",
        tiles: [tile.tile_url],
        tileSize: 256,
        attribution: ATTRIBUTION,
      });
      map.addLayer({
        id: LAYER_SRC,
        type: "raster",
        source: LAYER_SRC,
        paint: { "raster-opacity": 0.85 },
      });
    }
  }, [ready, tile]);

  // Seed marker.
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    markerRef.current?.remove();
    markerRef.current = null;
    if (shownSeed) {
      markerRef.current = new maplibregl.Marker({ color: "#ef4444" })
        .setLngLat([shownSeed.lon, shownSeed.lat])
        .addTo(map);
    }
  }, [shownSeed]);

  const removeLayer = () => {
    const map = mapRef.current;
    if (map?.getLayer(LAYER_SRC)) map.removeLayer(LAYER_SRC);
    if (map?.getSource(LAYER_SRC)) map.removeSource(LAYER_SRC);
  };

  return { containerRef, mapRef, removeLayer };
}
