/**
 * One Compare side: mints a `date_window` composite for the side's config and
 * binds it to *this side's* map via the shared `useRasterLayer` (which reads
 * the per-side `MapContext`). Minting is local to the side (not the global
 * layers store), and the expiry re-mint is per-instance — nothing here is
 * module-scoped, so the two maps never contend.
 */
import { useEffect, useMemo, useState } from "react";
import { mintTiles } from "../api/queries";
import type { Legend, TilesRequest } from "../api/types";
import { isoToMs, remintAtMs, retryDelayMs } from "../lib/time";
import { windowMeanDates } from "../lib/timeWindow";
import { useCompareStore } from "../stores/compareStore";
import type { Layer, LayerMint, LayerStatus } from "../stores/layersStore";
import { useRoiStore } from "../stores/roiStore";
import { useRasterLayer } from "./useRasterLayer";

export interface CompareSideState {
  status: LayerStatus;
  error: string | null;
  legend: Legend | null;
}

export function useCompareSide(side: "left" | "right"): CompareSideState {
  const cfg = useCompareStore((s) => s[side]);
  const roi = useRoiStore((s) => s.roi);

  const [mint, setMint] = useState<LayerMint | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [failures, setFailures] = useState(0);

  const key = useMemo(
    () =>
      JSON.stringify({
        dataset: cfg.dataset,
        product: cfg.product,
        roi: roi ?? null,
        viz_overrides: cfg.viz ?? null,
        auto_range: false,
        // The side's window (center ± halfDays) compiles to a mean composite —
        // the same wire path as the Explore layer, so a ±45 side never rides
        // the tiles half_window_days cap. half_window_days is vestigial here.
        composite: "mean",
        dates: windowMeanDates({ center: cfg.date, halfDays: cfg.halfDays }),
        half_window_days: 0,
      } satisfies TilesRequest),
    [cfg, roi],
  );

  // Mint on param change or expiry bump; keep the old tiles until the new mint
  // lands (useRasterLayer.setTiles swaps them) — no blank flash.
  useEffect(() => {
    let cancelled = false;
    mintTiles(JSON.parse(key) as TilesRequest)
      .then((res) => {
        if (cancelled) return;
        setMint({
          tileUrl: res.tile_url,
          mintedAt: Date.now(),
          expiresAt: isoToMs(res.expires_at),
          attribution: res.attribution,
          legend: res.legend,
          paramsKey: key,
        });
        setError(null);
        setFailures(0);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : String(e));
        setFailures((n) => n + 1);
      });
    return () => {
      cancelled = true;
    };
  }, [key, nonce]);

  // Per-instance expiry re-mint at 75 % of the tile URL's lifetime; if that
  // re-mint fails, retry with backoff rather than letting the tiles expire.
  useEffect(() => {
    if (!mint) return;
    const delay =
      failures > 0
        ? retryDelayMs(failures)
        : Math.max(0, remintAtMs(mint.mintedAt, mint.expiresAt) - Date.now());
    const timer = setTimeout(() => setNonce((n) => n + 1), delay);
    return () => clearTimeout(timer);
  }, [mint, failures]);

  const status: LayerStatus = error ? "error" : mint ? "ready" : "minting";
  const layer: Layer = {
    id: `cmp-${side}`,
    dataset: cfg.dataset,
    product: cfg.product,
    label: `${cfg.dataset} · ${cfg.product}`,
    opacity: 1,
    visible: true,
    vizOverrides: cfg.viz,
    autoRange: false,
    needsRef: false,
    ref: null,
    mint,
    status,
    error,
  };
  useRasterLayer(layer);

  return { status, error, legend: mint?.legend ?? null };
}
