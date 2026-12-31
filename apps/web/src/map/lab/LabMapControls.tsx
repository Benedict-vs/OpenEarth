import { useUnepSources } from "../../api/methaneQueries";
import { UnepAttribution } from "../../features/methane/UnepAttribution";
import { useMethaneStore } from "../../stores/methaneStore";
import { PLUME_COLOR_V001, PLUME_COLOR_V002 } from "./useEmitPlumeLayers";

interface Props {
  /** A detection with an image to show is open. */
  hasOverlay: boolean;
  /** A scene or detection is chosen, so there is a true-colour image to preview. */
  hasRgbScene: boolean;
  plumeCount: number | null;
  plumesFetching: boolean;
}

/** The toggles over the Lab map, and the legend of the published plumes shown on it. */
export function LabMapControls({ hasOverlay, hasRgbScene, plumeCount, plumesFetching }: Props) {
  const rgbEnabled = useMethaneStore((s) => s.rgbPreviewEnabled);
  const setRgbPreview = useMethaneStore((s) => s.setRgbPreview);
  const overlayVisible = useMethaneStore((s) => s.overlayVisible);
  const overlayOpacity = useMethaneStore((s) => s.overlayOpacity);
  const setOverlayVisible = useMethaneStore((s) => s.setOverlayVisible);
  const setOverlayOpacity = useMethaneStore((s) => s.setOverlayOpacity);
  const emitEnabled = useMethaneStore((s) => s.emitPlumesEnabled);
  const setEmitPlumes = useMethaneStore((s) => s.setEmitPlumes);
  const unepEnabled = useMethaneStore((s) => s.unepEnabled);
  const setUnep = useMethaneStore((s) => s.setUnep);
  const { data: unep, isFetching: unepFetching } = useUnepSources(unepEnabled);

  return (
    <>
      <div className="lab-toggles">
        {hasOverlay ? (
          <label
            className="lab-emit-toggle lab-overlay-control"
            title="ΔXCH4 overlay visibility and opacity — hide it to check the RGB below"
          >
            <input
              type="checkbox"
              checked={overlayVisible}
              onChange={(e) => setOverlayVisible(e.target.checked)}
            />
            <span>ΔXCH4</span>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={overlayOpacity}
              disabled={!overlayVisible}
              onChange={(e) => setOverlayOpacity(Number(e.target.value))}
            />
          </label>
        ) : null}
        <label
          className="lab-emit-toggle lab-rgb-toggle"
          title={
            hasRgbScene
              ? "True-colour view of the scene under review (context for placing the analysis area). Cloud-masked: s2cloudless-flagged pixels render transparent."
              : "Select a scene or detection to preview its true-colour image"
          }
        >
          <input
            type="checkbox"
            checked={rgbEnabled}
            disabled={!hasRgbScene}
            onChange={(e) => setRgbPreview(e.target.checked)}
          />
          <span>S2 RGB</span>
        </label>
        <label
          className="lab-emit-toggle"
          title="Methane sources UNEP has published plumes for. Click one to use its position. Only the position enters a run. The first use downloads UNEP's table (6 MB)."
        >
          <input
            type="checkbox"
            checked={unepEnabled}
            onChange={(e) => setUnep(e.target.checked)}
          />
          <span>UNEP sources</span>
          {unepEnabled ? (
            <span className="lab-emit-count">
              {unepFetching ? "…" : (unep?.sources.length ?? "—")}
            </span>
          ) : null}
        </label>
        <label
          className="lab-emit-toggle"
          title="EMIT methane plume complexes (independent evidence)"
        >
          <input
            type="checkbox"
            checked={emitEnabled}
            onChange={(e) => setEmitPlumes(e.target.checked)}
          />
          <span>EMIT plumes</span>
          {emitEnabled ? (
            <span className="lab-emit-count">
              {plumesFetching ? "…" : plumeCount != null ? plumeCount : "—"}
            </span>
          ) : null}
        </label>
      </div>
      {emitEnabled || (unepEnabled && unep) ? (
        <div className="lab-emit-legend">
          {emitEnabled ? (
            <>
              <span>
                <i style={{ background: PLUME_COLOR_V002 }} /> V002 (live)
              </span>
              <span>
                <i style={{ background: PLUME_COLOR_V001 }} /> V001 (GEE, ≤ Oct 2024)
              </span>
            </>
          ) : null}
          {unepEnabled && unep ? (
            <span>
              <UnepAttribution />
            </span>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
