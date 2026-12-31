import type maplibregl from "maplibre-gl";
import { useEffect, type RefObject } from "react";
import { mintTiles } from "../../api/queries";
import type { Site } from "../../api/types";
import { SITE_BOX_LAYER } from "./useLabMap";

const SCENE_RGB_SRC = "scene-rgb";

/**
 * True-colour preview of the scene under review, beneath the boxes — surface
 * context for placing the analysis area and the bare-eye false-positive check.
 */
export function useSceneRgb(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  rgbEnabled: boolean,
  site: Site | null,
  rgbSceneTime: string | null,
): void {
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const remove = () => {
      if (map.getLayer(`${SCENE_RGB_SRC}-layer`)) map.removeLayer(`${SCENE_RGB_SRC}-layer`);
      if (map.getSource(SCENE_RGB_SRC)) map.removeSource(SCENE_RGB_SRC);
    };
    remove();
    if (!rgbEnabled || !site || !rgbSceneTime) return;

    let stale = false;
    void mintTiles({
      dataset: "s2",
      product: "RGB",
      roi: site.bbox,
      composite: "single_scene",
      timestamp_ms: Date.parse(rgbSceneTime),
    } as Parameters<typeof mintTiles>[0])
      .then((tile) => {
        if (stale || map.getSource(SCENE_RGB_SRC)) return;
        map.addSource(SCENE_RGB_SRC, { type: "raster", tiles: [tile.tile_url], tileSize: 256 });
        map.addLayer(
          { id: `${SCENE_RGB_SRC}-layer`, type: "raster", source: SCENE_RGB_SRC },
          SITE_BOX_LAYER, // beneath the site/area boxes and all detection layers
        );
      })
      .catch(() => {
        // Preview is best-effort; the basemap stays.
      });
    return () => {
      stale = true; // re-runs start with remove(); unmount destroys the map anyway
    };
  }, [mapRef, ready, rgbEnabled, site, rgbSceneTime]);
}
