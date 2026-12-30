import type { Dataset, Product } from "../api/types";

/**
 * Products that render from one date window alone. Builder products need a
 * methane reference and `needs_ref` products a second window; Compare sides, the
 * Studio and time series carry neither, so the API refuses them there.
 */
export function singleWindowProducts(dataset: Dataset | null | undefined): Product[] {
  return dataset?.products.filter((p) => !p.requires_builder && !p.needs_ref) ?? [];
}
