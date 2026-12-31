import { useState } from "react";
import { submitScreening, useCreateSite } from "../../api/methaneQueries";
import { useCatalog } from "../../api/queries";
import { subscribeJob } from "../../api/sse";
import type { Hotspot, ScreeningRequest } from "../../api/types";
import { productBounds } from "../../lib/coverage";
import { describeApiError } from "../../lib/apiError";
import { useMethaneStore } from "../../stores/methaneStore";
import { PeriodPicker } from "../explore/PeriodPicker";

/** A 0.3° box around a hotspot cell (for "create site here"). */
function cellBox(lat: number, lon: number) {
  const h = 0.15;
  return { kind: "bbox" as const, west: lon - h, south: lat - h, east: lon + h, north: lat + h };
}

export function ScreeningDialog({ onClose }: { onClose: () => void }) {
  const site = useMethaneStore((s) => s.selectedSite);
  const createSite = useCreateSite();
  const [dates, setDates] = useState({ start: "2023-06-01", end: "2023-09-01" });
  const [status, setStatus] = useState<string>("");
  const [running, setRunning] = useState(false);
  const [hotspots, setHotspots] = useState<Hotspot[]>([]);
  // Screening reads the S5P OFFL L3 CH4 archive (first granule 2019-02-08).
  const { data: catalog } = useCatalog();
  const bounds = productBounds(catalog, "s5p", "CH4");

  const bbox = site
    ? site.bbox
    : { kind: "bbox" as const, west: 53.5, south: 38.0, east: 54.5, north: 39.0 };

  const run = async () => {
    setHotspots([]);
    setRunning(true);
    setStatus("Submitting…");
    const body: ScreeningRequest = {
      roi: bbox,
      start: dates.start,
      end: dates.end,
      background_days: 30,
      cell_deg: 0.05,
      sigma_thresh: 2,
      top_n: 50,
    };
    let jobId: string;
    try {
      jobId = (await submitScreening(body)).job_id;
    } catch (err) {
      setStatus(`Error: ${describeApiError(err)}`);
      setRunning(false);
      return;
    }
    subscribeJob(jobId, {
      onProgress: (d) => setStatus(`${d.done}/${d.total} · ${d.message ?? ""}`),
      onDone: (d) => {
        setStatus("Done");
        setRunning(false);
        setHotspots(((d.result as { hotspots?: Hotspot[] }).hotspots ?? []).slice(0, 30));
      },
      onError: (d) => {
        setStatus(`Error: ${d.detail}`);
        setRunning(false);
      },
    });
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal screening-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>Screen region (TROPOMI)</h3>
          <button className="mini" onClick={onClose}>
            ✕
          </button>
        </div>
        <p className="muted screening-note">
          Regional pre-screen on Sentinel-5P (TROPOMI) XCH4: flags grid cells with persistent
          enhancement over the background — a coarse where-to-look pass, not a plume detection.
          Follow up on a hotspot with a site + Sentinel-2 analysis.
        </p>
        <p className="muted">
          {site ? `Region: ${site.name}` : "Region: default Turkmenistan box"}
        </p>
        <PeriodPicker
          period={dates}
          onChange={(start, end) => setDates({ start, end })}
          label="Screening period"
          bounds={bounds}
        />
        <button className="primary" onClick={() => void run()} disabled={running}>
          Run screening
        </button>
        {status ? <p className="muted">{status}</p> : null}
        {createSite.isError ? (
          <p className="error-text">{describeApiError(createSite.error)}</p>
        ) : null}

        {hotspots.length > 0 ? (
          <table className="hotspot-table">
            <thead>
              <tr>
                <th>Lat</th>
                <th>Lon</th>
                <th title="mean enhancement">Enh (ppb)</th>
                <th title="score = mean / σ">Score</th>
                <th title="weeks flagged / observed">Wk</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {hotspots.map((h, i) => (
                <tr key={i}>
                  <td>{h.lat.toFixed(3)}</td>
                  <td>{h.lon.toFixed(3)}</td>
                  <td>{h.mean_enh_ppb.toFixed(1)}</td>
                  <td>{h.score.toFixed(1)}</td>
                  <td>
                    {h.weeks_flagged}/{h.weeks_observed}
                  </td>
                  <td>
                    <button
                      className="mini"
                      onClick={() =>
                        createSite.mutate({
                          name: `Hotspot ${h.lat.toFixed(2)},${h.lon.toFixed(2)}`,
                          bbox: cellBox(h.lat, h.lon),
                        })
                      }
                    >
                      + Site
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </div>
    </div>
  );
}
