import type { EmbeddingTile } from "../../api/types";
import type { EmbedMode } from "./useMintedTile";

export function EmbedLegend({ tile, mode }: { tile: EmbeddingTile; mode: EmbedMode }) {
  const { legend } = tile;
  if (mode === "cluster") {
    return (
      <div className="embed-legend">
        <div className="embed-legend-title">{tile.n_clusters} clusters (arbitrary labels)</div>
        <div className="embed-swatches">
          {legend.palette.map((c, i) => (
            <span
              key={i}
              className="embed-swatch"
              style={{ background: c }}
              title={`cluster ${i}`}
            />
          ))}
        </div>
      </div>
    );
  }
  const gradient = `linear-gradient(to right, ${legend.palette.join(", ")})`;
  return (
    <div className="embed-legend">
      <div className="embed-legend-title">
        {legend.unit}
        {mode === "similarity" && tile.seed_norm != null ? (
          <span className="embed-norm" title="‖seed‖ — unit-norm sanity check">
            {" "}
            ‖seed‖ = {tile.seed_norm.toFixed(3)}
          </span>
        ) : null}
      </div>
      <div className="embed-ramp" style={{ background: gradient }} />
      <div className="embed-ramp-labels">
        <span>{legend.min}</span>
        <span>{legend.max}</span>
      </div>
      <p className="muted embed-legend-desc">{legend.description}</p>
    </div>
  );
}
