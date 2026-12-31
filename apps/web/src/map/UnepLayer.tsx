import type { ExpressionSpecification, GeoJSONSource, Map, MapLayerMouseEvent } from "maplibre-gl";
import { useEffect, useMemo, useState, type RefObject } from "react";
import { useOpenUnepSource, useUnepComparison, useUnepSources } from "../api/methaneQueries";
import type { UnepComparison, UnepSource } from "../api/types";
import { describeApiError } from "../lib/apiError";
import { formatEmission } from "../lib/methane";
import { UNEP_OUTLINE_LAYERS } from "../lib/unep";
import { useMethaneStore } from "../stores/methaneStore";

const SOURCES = "unep-sources";
const OUTLINE = "unep-outline";
const COLOR = "#c084fc";
const EDGE_COLOR = "#1e1033"; // the ΔXCH4 colours swallow a bare purple line

const EMPTY: GeoJSON.FeatureCollection = { type: "FeatureCollection", features: [] };
// Sources seen often are drawn larger: 1 plume 4 px, 500 plumes about 10 px.
const RADIUS: ExpressionSpecification = ["+", 4, ["ln", ["get", "n_plumes"]]];

function sourcePoints(sources: UnepSource[]): GeoJSON.FeatureCollection {
  return {
    type: "FeatureCollection",
    features: sources.map((s) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [s.lon, s.lat] },
      properties: { source_id: s.source_id, n_plumes: s.n_plumes },
    })),
  };
}

function outlines(comparison: UnepComparison | undefined): GeoJSON.FeatureCollection {
  return {
    type: "FeatureCollection",
    features: (comparison?.plumes ?? []).map((p) => ({
      type: "Feature",
      geometry: p.outline as unknown as GeoJSON.Geometry,
      properties: {},
    })),
  };
}

/** UNEP's known sources, and its outline for the selected detection's image. */
export function UnepLayer({ mapRef, ready }: { mapRef: RefObject<Map | null>; ready: boolean }) {
  const enabled = useMethaneStore((s) => s.unepEnabled);
  const detId = useMethaneStore((s) => s.selectedDetectionId);
  const { data } = useUnepSources(enabled);
  const { data: comparison } = useUnepComparison(detId, enabled);
  const [pickedId, setPickedId] = useState<string | null>(null);
  const picked = enabled ? data?.sources.find((s) => s.source_id === pickedId) : undefined;

  const points = useMemo(
    () => (enabled && data ? sourcePoints(data.sources) : EMPTY),
    [enabled, data],
  );
  const shapes = useMemo(() => (enabled ? outlines(comparison) : EMPTY), [enabled, comparison]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    map.addSource(OUTLINE, { type: "geojson", data: EMPTY });
    const [edge, line] = UNEP_OUTLINE_LAYERS;
    map.addLayer({
      id: edge,
      type: "line",
      source: OUTLINE,
      paint: { "line-color": EDGE_COLOR, "line-width": 5 },
    });
    map.addLayer({
      id: line,
      type: "line",
      source: OUTLINE,
      paint: { "line-color": COLOR, "line-width": 2.5 },
    });
    map.addSource(SOURCES, { type: "geojson", data: EMPTY });
    map.addLayer({
      id: SOURCES,
      type: "circle",
      source: SOURCES,
      paint: {
        "circle-radius": RADIUS,
        "circle-color": COLOR,
        "circle-opacity": 0.35,
        "circle-stroke-color": COLOR,
        "circle-stroke-width": 1.5,
      },
    });
    const enter = () => void (map.getCanvas().style.cursor = "pointer");
    const leave = () => void (map.getCanvas().style.cursor = "");
    const click = (e: MapLayerMouseEvent) => {
      // "Click map…" modes own the next click.
      const { placingArea, placingSource } = useMethaneStore.getState();
      if (placingArea || placingSource) return;
      setPickedId(String(e.features?.[0]?.properties.source_id ?? ""));
    };
    map.on("mouseenter", SOURCES, enter);
    map.on("mouseleave", SOURCES, leave);
    map.on("click", SOURCES, click);
    // No cleanup: the layers and handlers live and die with the map (LabMap removes it).
  }, [mapRef, ready]);

  useEffect(() => {
    if (ready) (mapRef.current?.getSource(SOURCES) as GeoJSONSource | undefined)?.setData(points);
  }, [mapRef, ready, points]);

  useEffect(() => {
    if (ready) (mapRef.current?.getSource(OUTLINE) as GeoJSONSource | undefined)?.setData(shapes);
  }, [mapRef, ready, shapes]);

  return picked ? <SourceCard source={picked} onClose={() => setPickedId(null)} /> : null;
}

function SourceCard({ source, onClose }: { source: UnepSource; onClose: () => void }) {
  const open = useOpenUnepSource();
  return (
    <div className="unep-card" role="dialog" aria-label="UNEP source">
      <div className="unep-card-head">
        <strong>UNEP source</strong>
        <button className="mini" aria-label="Close" onClick={onClose}>
          ✕
        </button>
      </div>
      <p>
        {source.lat.toFixed(4)}°, {source.lon.toFixed(4)}°
      </p>
      <p>
        {source.n_plumes === 1
          ? `1 published plume, on ${source.first}`
          : `${source.n_plumes} published plumes, ${source.first} to ${source.last}`}
        , {source.n_plumes === 1 ? "" : "median "}
        {formatEmission(source.q_median_kg_h, null)}
      </p>
      <p className="muted">
        {source.last_sentinel2
          ? `Last seen by Sentinel-2 on ${source.last_sentinel2}.`
          : "Only seen by Landsat so far. The Lab works with Sentinel-2 images."}
      </p>
      <button
        className="primary"
        disabled={open.isPending}
        onClick={() => open.mutate(source, { onSuccess: onClose })}
      >
        {open.isPending ? "Opening…" : "Use as source point"}
      </button>
      {open.isError ? <p className="error-text">{describeApiError(open.error)}</p> : null}
    </div>
  );
}
