/**
 * The Methane Lab's own imperative MapLibre instance (separate from Explore's).
 * Renders, for the selected detection: an S2 RGB context raster, the ΔXCH4
 * overlay image, the plume-mask outline, and a rotated wind-arrow marker.
 *
 * The order of the hooks is the order their effects run in.
 */
import { useDetectionDetail, useEmitPlumes } from "../api/methaneQueries";
import { useMethaneStore } from "../stores/methaneStore";
import { LabMapControls } from "./lab/LabMapControls";
import { useDetectionLayers, useOverlayPaint } from "./lab/useDetectionLayers";
import { useEmitPlumeLayers } from "./lab/useEmitPlumeLayers";
import { useLabMap } from "./lab/useLabMap";
import { useMapPick } from "./lab/useMapPick";
import { useSceneRgb } from "./lab/useSceneRgb";
import { useSourceMarker } from "./lab/useSourceMarker";
import { UnepLayer } from "./UnepLayer";

function placeArea(point: { lat: number; lon: number }): void {
  const { setAnalysisArea, setPlacingArea } = useMethaneStore.getState();
  setAnalysisArea(point);
  setPlacingArea(false);
}

function placeSource(point: { lat: number; lon: number }): void {
  const { setSourcePoint, setPlacingSource } = useMethaneStore.getState();
  setSourcePoint(point);
  setPlacingSource(false);
}

export function LabMap() {
  const site = useMethaneStore((s) => s.selectedSite);
  const detId = useMethaneStore((s) => s.selectedDetectionId);
  const area = useMethaneStore((s) => s.analysisArea);
  const placing = useMethaneStore((s) => s.placingArea);
  const sourcePoint = useMethaneStore((s) => s.sourcePoint);
  const placingSource = useMethaneStore((s) => s.placingSource);
  const targetSceneTime = useMethaneStore((s) => s.targetSceneTime);
  const rgbEnabled = useMethaneStore((s) => s.rgbPreviewEnabled);
  const overlayVisible = useMethaneStore((s) => s.overlayVisible);
  const overlayOpacity = useMethaneStore((s) => s.overlayOpacity);
  const emitEnabled = useMethaneStore((s) => s.emitPlumesEnabled);
  const dates = useMethaneStore((s) => s.dates);
  const { data: detail } = useDetectionDetail(detId);
  const { data: plumes, isFetching: plumesFetching } = useEmitPlumes(
    site,
    dates.start,
    dates.end,
    emitEnabled,
  );
  // A selected detection's own scene wins: its ΔXCH4 overlay sits on top, and
  // the bare-eye check is only meaningful against the same acquisition.
  // (Picking a new target row deselects the detection — SceneStrip.)
  const rgbSceneTime = detId ? (detail?.scene_time_utc ?? null) : targetSceneTime;

  const { containerRef, mapRef, ready } = useLabMap(site, area);
  useOverlayPaint(mapRef, ready, overlayVisible, overlayOpacity);
  useSceneRgb(mapRef, ready, rgbEnabled, site, rgbSceneTime);
  // "Place on map" and "Pick on map" (the store arms only one at a time).
  useMapPick(mapRef, placing, placeArea);
  useMapPick(mapRef, placingSource, placeSource);
  useSourceMarker(mapRef, ready, sourcePoint);
  useDetectionLayers(mapRef, ready, detId, detail);
  useEmitPlumeLayers(mapRef, ready, emitEnabled, plumes);

  return (
    <div ref={containerRef} className="lab-map" data-testid="lab-map">
      <LabMapControls
        hasOverlay={!!detId && !!detail?.overlay_bounds}
        hasRgbScene={!!rgbSceneTime}
        plumeCount={emitEnabled ? (plumes?.plumes.length ?? null) : null}
        plumesFetching={plumesFetching}
      />
      <UnepLayer mapRef={mapRef} ready={ready} />
    </div>
  );
}
