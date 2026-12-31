import maplibregl from "maplibre-gl";
import { useEffect, useRef, useState } from "react";
import type { BBoxIn, Site } from "../../api/types";
import { type AnalysisArea, analysisAreaToBBox } from "../../lib/analysisArea";
import { BASEMAP_STYLES, DEFAULT_BASEMAP } from "../basemap";

const BOX_SRC = "site-box";
const AREA_SRC = "analysis-area";
/** The lowest of the Lab's own layers: imagery goes beneath it. */
export const SITE_BOX_LAYER = "site-box-line";

const AREA_COLOR = "#f472b6";

function boxGeoJSON(site: Site): GeoJSON.Feature {
  const { west, south, east, north } = site.bbox;
  return {
    type: "Feature",
    properties: {},
    geometry: {
      type: "LineString",
      coordinates: [
        [west, north],
        [east, north],
        [east, south],
        [west, south],
        [west, north],
      ],
    },
  };
}

function areaGeoJSON(bbox: BBoxIn): GeoJSON.Feature {
  const { west, south, east, north } = bbox;
  return {
    type: "Feature",
    properties: {},
    geometry: {
      type: "Polygon",
      coordinates: [
        [
          [west, north],
          [east, north],
          [east, south],
          [west, south],
          [west, north],
        ],
      ],
    },
  };
}

/** The Lab's map with the two outlines it always carries: the site and the analysis area. */
export function useLabMap(site: Site | null, area: AnalysisArea | null) {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  // State, not a ref: every layer effect lists `ready` as a dependency, so work
  // skipped before the style loaded re-runs once it has. With a ref, a remount
  // (leaving the Lab and coming back) bailed out early and never re-drew the
  // site box, analysis area, RGB or overlay.
  const [ready, setReady] = useState(false);

  // Create the map once.
  useEffect(() => {
    const map = new maplibregl.Map({
      container: containerRef.current!,
      style: BASEMAP_STYLES[DEFAULT_BASEMAP],
      center: [54.2, 38.5],
      zoom: 8,
      attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-left");
    mapRef.current = map;
    map.on("load", () => {
      map.addSource(BOX_SRC, {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
      map.addLayer({
        id: SITE_BOX_LAYER,
        type: "line",
        source: BOX_SRC,
        paint: { "line-color": "#38bdf8", "line-width": 1.5, "line-dasharray": [2, 2] },
      });
      map.addSource(AREA_SRC, {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
      map.addLayer({
        id: `${AREA_SRC}-fill`,
        type: "fill",
        source: AREA_SRC,
        paint: { "fill-color": AREA_COLOR, "fill-opacity": 0.08 },
      });
      map.addLayer({
        id: `${AREA_SRC}-line`,
        type: "line",
        source: AREA_SRC,
        paint: { "line-color": AREA_COLOR, "line-width": 2 },
      });
      setReady(true);
    });
    return () => {
      setReady(false);
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Fit to the selected site and draw its box (cleared when the site is deselected/deleted).
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const src = map.getSource(BOX_SRC) as maplibregl.GeoJSONSource | undefined;
    src?.setData({ type: "FeatureCollection", features: site ? [boxGeoJSON(site)] : [] });
    if (!site) return;
    map.fitBounds(
      [
        [site.bbox.west, site.bbox.south],
        [site.bbox.east, site.bbox.north],
      ],
      { padding: 40, duration: 600 },
    );
  }, [ready, site]);

  // Keep the analysis-area box (the chip actually analyzed) in sync.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const src = map.getSource(AREA_SRC) as maplibregl.GeoJSONSource | undefined;
    src?.setData({
      type: "FeatureCollection",
      features: area ? [areaGeoJSON(analysisAreaToBBox(area))] : [],
    });
  }, [ready, area]);

  return { containerRef, mapRef, ready };
}
