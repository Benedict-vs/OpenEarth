import {
  MAX_ANALYSIS_KM,
  MIN_ANALYSIS_KM,
  analysisAreaPx,
  isInAnalysisArea,
} from "../../lib/analysisArea";
import { useMethaneStore } from "../../stores/methaneStore";
import { CoordFields } from "./CoordFields";

/**
 * The chip-sized sub-area actually analyzed. Site ROIs are browse-scale
 * (~100 km) while the 20 m retrieval chip caps at 1024 px (~20 km), so the
 * user positions a small square within the site: sized here, recentred by
 * clicking the map ("Place on map").
 */
export function AnalysisAreaControls() {
  const area = useMethaneStore((s) => s.analysisArea);
  const setArea = useMethaneStore((s) => s.setAnalysisArea);
  const placing = useMethaneStore((s) => s.placingArea);
  const setPlacing = useMethaneStore((s) => s.setPlacingArea);
  const source = useMethaneStore((s) => s.sourcePoint);
  const setSource = useMethaneStore((s) => s.setSourcePoint);
  const placingSource = useMethaneStore((s) => s.placingSource);
  const setPlacingSource = useMethaneStore((s) => s.setPlacingSource);
  if (!area) return null;

  const px = analysisAreaPx(area.sizeKm);
  const sourceOutside = source !== null && !isInAnalysisArea(area, source.lat, source.lon);
  return (
    <div className="analysis-area">
      <div className="analysis-area-head">
        <span>Analysis area</span>
        <button
          className={placing ? "ghost place-button active" : "ghost place-button"}
          title="Click the map to recentre the analysis area"
          onClick={() => setPlacing(!placing)}
        >
          {placing ? "Click map…" : "Place on map"}
        </button>
      </div>
      <CoordFields
        label="Area centre"
        value={{ lat: area.lat, lon: area.lon }}
        onCommit={(v) => v && setArea({ lat: v.lat, lon: v.lon })}
      />
      <label className="slider-row">
        Size: <b>{area.sizeKm} km</b>
        <input
          type="range"
          min={MIN_ANALYSIS_KM}
          max={MAX_ANALYSIS_KM}
          step={1}
          value={area.sizeKm}
          onChange={(e) => setArea({ sizeKm: Number(e.target.value) })}
        />
      </label>
      <p className="muted analysis-area-caption">
        {px}×{px} px @ 20 m · centre {area.lat.toFixed(4)}°, {area.lon.toFixed(4)}°
      </p>

      <div className="analysis-area-head source-head">
        <span title="Optional known emitter location. With a comparison image, a test made for known sources decides whether a plume starts there (±60 m), and measures it. A mark elsewhere carries the warning “Not at your source”.">
          Source point <span className="muted">(optional)</span>
        </span>
        <button
          className={placingSource ? "ghost place-button active" : "ghost place-button"}
          title="Click the map to set the source point"
          onClick={() => setPlacingSource(!placingSource)}
        >
          {placingSource ? "Click map…" : "Pick on map"}
        </button>
      </div>
      <CoordFields label="Source" optional value={source} onCommit={setSource} />
      {sourceOutside ? (
        <p className="error-text small">
          Outside the analysis area — it would be ignored.{" "}
          <button
            className="link-button"
            onClick={() => source && setArea({ lat: source.lat, lon: source.lon })}
          >
            Centre area on source
          </button>
        </p>
      ) : (
        <p className="muted small">
          {source
            ? "With a comparison image, a separate test decides whether a plume starts at this point (±60 m). A mark elsewhere is flagged, with its distance."
            : "Without one, the strongest blob anywhere in the area is reported."}
          {source ? (
            <>
              {" "}
              <button className="link-button" onClick={() => setSource(null)}>
                clear
              </button>
            </>
          ) : null}
        </p>
      )}
    </div>
  );
}
