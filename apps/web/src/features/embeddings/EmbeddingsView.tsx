/**
 * Embeddings Explorer — AlphaEarth satellite-embedding similarity / change / clusters.
 * The CC-BY attribution is mandatory and shown in the footer.
 */
import { useEffect, useMemo, useState } from "react";
import {
  mintChange,
  mintCluster,
  mintSimilarity,
  useEmbeddingYears,
} from "../../api/embeddingsQueries";
import { viewportBBox } from "../../lib/geo";
import { EmbedLegend } from "./EmbedLegend";
import { ATTRIBUTION, useEmbedMap, type Seed } from "./useEmbedMap";
import { useMintedTile, useTileRenewal, type EmbedMode } from "./useMintedTile";

export function EmbeddingsView() {
  const { data: yearsData } = useEmbeddingYears(true);
  const years = useMemo(() => yearsData?.years ?? [], [yearsData]);

  const [mode, setMode] = useState<EmbedMode>("similarity");
  const [year, setYear] = useState<number | null>(null);
  const [yearB, setYearB] = useState<number | null>(null);
  const [k, setK] = useState(6);
  const [seed, setSeed] = useState<Seed | null>(null);
  const minted = useMintedTile();
  const { tile, busy, error, run } = minted;

  // Default the years once the collection range arrives (newest for the single-year
  // modes; an earlier year for the change B-slot).
  useEffect(() => {
    const newest = years.at(-1);
    const oldest = years.at(0);
    if (newest !== undefined && oldest !== undefined && year === null) {
      // Set once, not derived: a chosen pair must not move when the range grows.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setYear(newest);
      setYearB(oldest);
    }
  }, [years, year]);

  const { containerRef, mapRef, removeLayer } = useEmbedMap(
    tile,
    mode === "similarity" ? seed : null,
    (point) => {
      if (mode === "similarity") setSeed(point);
    },
  );
  useTileRenewal(minted);

  // Similarity: re-mint when the seed or year changes.
  useEffect(() => {
    if (mode !== "similarity" || !seed || year === null) return;
    void run(() => mintSimilarity({ lat: seed.lat, lon: seed.lon, year }));
  }, [mode, seed, year, run]);

  // Change: re-mint when either year changes.
  useEffect(() => {
    if (mode !== "change" || year === null || yearB === null) return;
    void run(() => mintChange({ year_a: yearB, year_b: year }));
  }, [mode, year, yearB, run]);

  const runCluster = () => {
    const map = mapRef.current;
    if (!map || year === null) return;
    const b = map.getBounds();
    const view = viewportBBox({
      west: b.getWest(),
      south: b.getSouth(),
      east: b.getEast(),
      north: b.getNorth(),
    });
    void run(() => mintCluster({ roi: { kind: "bbox", ...view }, year, k }));
  };

  const switchMode = (m: EmbedMode) => {
    if (m === mode) return; // its layer would be cleared, and for Change not requested again
    setMode(m);
    minted.reset();
    removeLayer();
  };

  return (
    <div className="embeddings-view">
      <aside className="embed-panel">
        <h3>Embeddings Explorer</h3>
        <p className="muted embed-intro">
          AlphaEarth learned 64-D annual embeddings (10 m). Unit-norm, so the dot product is cosine
          similarity.
        </p>

        <div className="embed-modes">
          {(["similarity", "change", "cluster"] as const).map((m) => (
            <button
              key={m}
              className={mode === m ? "toggle active" : "toggle"}
              onClick={() => switchMode(m)}
            >
              {m === "similarity" ? "Similarity" : m === "change" ? "Change" : "Clusters"}
            </button>
          ))}
        </div>

        {mode === "similarity" && (
          <div className="embed-controls">
            <label>
              Year
              <YearSelect years={years} value={year} onChange={setYear} />
            </label>
            <p className="muted embed-hint">
              {seed
                ? `Seed: ${seed.lat.toFixed(4)}, ${seed.lon.toFixed(4)} — find places like this.`
                : "Click the map to drop a seed; the layer lights up look-alike surfaces."}
            </p>
          </div>
        )}

        {mode === "change" && (
          <div className="embed-controls">
            <label>
              From
              <YearSelect years={years} value={yearB} onChange={setYearB} />
            </label>
            <label>
              To
              <YearSelect years={years} value={year} onChange={setYear} />
            </label>
            <p className="muted embed-hint">Bright = surface changed between the two years.</p>
          </div>
        )}

        {mode === "cluster" && (
          <div className="embed-controls">
            <label>
              Year
              <YearSelect years={years} value={year} onChange={setYear} />
            </label>
            <label className="embed-krow">
              Clusters (k): {k}
              <input
                type="range"
                min={2}
                max={12}
                value={k}
                onChange={(e) => setK(Number(e.target.value))}
              />
            </label>
            <button className="primary" onClick={runCluster} disabled={busy}>
              {busy ? "Clustering…" : "Cluster this view"}
            </button>
            <p className="muted embed-hint">k-means over the current viewport (pinned seed).</p>
          </div>
        )}

        {busy && mode !== "cluster" ? <p className="muted">Rendering…</p> : null}
        {error ? <p className="embed-error">{error}</p> : null}

        {tile ? <EmbedLegend tile={tile} mode={mode} /> : null}

        <p className="embed-attribution">{ATTRIBUTION} (CC-BY 4.0)</p>
      </aside>

      <div className="embed-map-wrap">
        <div ref={containerRef} className="embed-map" data-testid="embed-map" />
      </div>
    </div>
  );
}

function YearSelect({
  years,
  value,
  onChange,
}: {
  years: number[];
  value: number | null;
  onChange: (y: number) => void;
}) {
  return (
    <select
      value={value ?? ""}
      onChange={(e) => onChange(Number(e.target.value))}
      disabled={!years.length}
    >
      {years.map((y) => (
        <option key={y} value={y}>
          {y}
        </option>
      ))}
    </select>
  );
}
