import maplibregl from "maplibre-gl";
import { useEffect, useRef, type RefObject } from "react";
import type { EmitPlume, EmitPlumes } from "../../api/types";
import { isPlacing } from "../../stores/methaneStore";

const PLUME_SRC = "emit-plumes";

// Provenance styling: amber = frozen GEE V001 mirror, emerald = live LP DAAC V002.
export const PLUME_COLOR_V001 = "#fbbf24";
export const PLUME_COLOR_V002 = "#34d399";

/** EMIT plume overlay: outlines styled by provenance, click for q ± σ. */
export function useEmitPlumeLayers(
  mapRef: RefObject<maplibregl.Map | null>,
  ready: boolean,
  emitEnabled: boolean,
  plumes: EmitPlumes | undefined,
): void {
  /** Detaches the overlay's map handlers and popup, which outlive its layers. */
  const detachPlumes = useRef<(() => void) | null>(null);

  // The handlers go with the map (useLabMap removes it).
  useEffect(
    () => () => {
      detachPlumes.current = null;
    },
    [],
  );

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    if (!emitEnabled || !plumes) {
      detachPlumes.current?.();
      detachPlumes.current = null;
      removePlumeLayers(map);
      return;
    }
    const fc = plumesFeatureCollection(plumes);
    const existing = map.getSource(PLUME_SRC) as maplibregl.GeoJSONSource | undefined;
    if (existing) {
      existing.setData(fc);
    } else {
      detachPlumes.current = addPlumeLayers(map, fc);
    }
  }, [mapRef, ready, emitEnabled, plumes]);
}

/** GeoJSON FeatureCollection from a plume list; properties drive styling + popups. */
function plumesFeatureCollection(plumes: EmitPlumes): GeoJSON.FeatureCollection {
  return {
    type: "FeatureCollection",
    features: plumes.plumes.map((p: EmitPlume) => ({
      type: "Feature",
      geometry: p.outline as unknown as GeoJSON.Geometry,
      properties: {
        plume_id: p.plume_id,
        provenance: p.provenance,
        time_utc: p.time_utc,
        max_enh_ppm_m: p.max_enh_ppm_m,
        q_kg_h: p.q_kg_h,
        q_sigma_kg_h: p.q_sigma_kg_h,
      },
    })),
  };
}

/** Draws the plumes; returns the cleanup for their handlers and popup. */
function addPlumeLayers(map: maplibregl.Map, fc: GeoJSON.FeatureCollection): () => void {
  map.addSource(PLUME_SRC, { type: "geojson", data: fc });
  const colorByProvenance: maplibregl.ExpressionSpecification = [
    "match",
    ["get", "provenance"],
    "lpdaac_v002",
    PLUME_COLOR_V002,
    PLUME_COLOR_V001,
  ];
  map.addLayer({
    id: `${PLUME_SRC}-fill`,
    type: "fill",
    source: PLUME_SRC,
    paint: { "fill-color": colorByProvenance, "fill-opacity": 0.18 },
  });
  // line-dasharray is not data-driven, so split solid (V002) from dashed (V001).
  map.addLayer({
    id: `${PLUME_SRC}-line-v002`,
    type: "line",
    source: PLUME_SRC,
    filter: ["==", ["get", "provenance"], "lpdaac_v002"],
    paint: { "line-color": PLUME_COLOR_V002, "line-width": 2 },
  });
  map.addLayer({
    id: `${PLUME_SRC}-line-v001`,
    type: "line",
    source: PLUME_SRC,
    filter: ["==", ["get", "provenance"], "gee_v001"],
    paint: { "line-color": PLUME_COLOR_V001, "line-width": 2, "line-dasharray": [2, 2] },
  });

  const popup = new maplibregl.Popup({ closeButton: false, maxWidth: "260px" });
  // "Click map…" modes own the next click and the crosshair.
  const setCursor = (cursor: string) => {
    if (!isPlacing()) map.getCanvas().style.cursor = cursor;
  };
  const enter = () => setCursor("pointer");
  const leave = () => setCursor("");
  const click = (e: maplibregl.MapLayerMouseEvent) => {
    const f = e.features?.[0];
    if (!f || isPlacing()) return;
    popup
      .setLngLat(e.lngLat)
      .setHTML(plumePopupHtml(f.properties ?? {}))
      .addTo(map);
  };
  const layers = [`${PLUME_SRC}-line-v002`, `${PLUME_SRC}-line-v001`, `${PLUME_SRC}-fill`];
  for (const layer of layers) {
    map.on("mouseenter", layer, enter);
    map.on("mouseleave", layer, leave);
    map.on("click", layer, click);
  }
  return () => {
    for (const layer of layers) {
      map.off("mouseenter", layer, enter);
      map.off("mouseleave", layer, leave);
      map.off("click", layer, click);
    }
    popup.remove();
  };
}

function removePlumeLayers(map: maplibregl.Map) {
  for (const layer of [`${PLUME_SRC}-fill`, `${PLUME_SRC}-line-v002`, `${PLUME_SRC}-line-v001`]) {
    if (map.getLayer(layer)) map.removeLayer(layer);
  }
  if (map.getSource(PLUME_SRC)) map.removeSource(PLUME_SRC);
}

function plumePopupHtml(props: Record<string, unknown>): string {
  const provenance =
    props.provenance === "lpdaac_v002" ? "V002 (LP DAAC, live)" : "V001 (GEE mirror)";
  const time = String(props.time_utc ?? "")
    .slice(0, 16)
    .replace("T", " ");
  const enh = num(props.max_enh_ppm_m);
  const q = num(props.q_kg_h);
  const qSigma = num(props.q_sigma_kg_h);
  const rows: string[] = [
    `<strong>EMIT plume</strong> · ${provenance}`,
    `<div class="pp-time">${escapeHtml(time)} UTC</div>`,
  ];
  if (enh != null) rows.push(`<div>Max enhancement: ${enh.toFixed(0)} ppm·m</div>`);
  if (q != null) {
    const sig = qSigma != null ? ` ± ${qSigma.toFixed(0)}` : "";
    rows.push(`<div>Emission rate: ${q.toFixed(0)}${sig} kg/h</div>`);
  }
  return `<div class="emit-popup">${rows.join("")}</div>`;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function escapeHtml(s: string): string {
  return s.replace(
    /[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!,
  );
}
