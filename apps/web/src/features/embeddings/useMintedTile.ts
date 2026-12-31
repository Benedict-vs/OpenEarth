import { useCallback, useEffect, useRef, useState } from "react";
import type { EmbeddingTile } from "../../api/types";
import { isoToMs, remintAtMs, retryDelayMs } from "../../lib/time";

export type EmbedMode = "similarity" | "change" | "cluster";

type Mint = () => Promise<EmbeddingTile>;

/** The one tile layer on show and the request behind it. */
export function useMintedTile() {
  const [tile, setTile] = useState<EmbeddingTile | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [mintedAt, setMintedAt] = useState(0);
  const [failures, setFailures] = useState(0);
  // Newest request wins; `reset` retires whatever is still in flight.
  const requestRef = useRef(0);
  const lastMintRef = useRef<Mint | null>(null);

  const run = useCallback(async (fn: Mint) => {
    const request = ++requestRef.current;
    const live = () => request === requestRef.current;
    lastMintRef.current = fn;
    setBusy(true);
    setError(null);
    try {
      const minted = await fn();
      if (!live()) return;
      setTile(minted);
      setMintedAt(Date.now());
      setFailures(0);
    } catch (e) {
      if (!live()) return;
      setError((e as Error)?.message ?? "Request failed.");
      setFailures((n) => n + 1);
    } finally {
      if (live()) setBusy(false);
    }
  }, []);

  const reset = () => {
    requestRef.current += 1;
    lastMintRef.current = null;
    setBusy(false);
    setTile(null);
    setError(null);
    setFailures(0);
  };

  return { tile, busy, error, mintedAt, failures, lastMintRef, run, reset };
}

/** Tile URLs die after a few hours: renew the shown layer at 75 % of its life,
 *  and back off if the renewal fails. */
export function useTileRenewal({
  tile,
  mintedAt,
  failures,
  lastMintRef,
  run,
}: ReturnType<typeof useMintedTile>): void {
  useEffect(() => {
    if (!tile) return;
    const delay =
      failures > 0
        ? retryDelayMs(failures)
        : Math.max(0, remintAtMs(mintedAt, isoToMs(tile.expires_at)) - Date.now());
    const timer = setTimeout(() => {
      if (lastMintRef.current) void run(lastMintRef.current);
    }, delay);
    return () => clearTimeout(timer);
  }, [tile, mintedAt, failures, lastMintRef, run]);
}
