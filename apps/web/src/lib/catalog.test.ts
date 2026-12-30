import { describe, expect, it } from "vitest";
import type { Dataset, Product } from "../api/types";
import { singleWindowProducts } from "./catalog";

const product = (key: string, over: Partial<Product> = {}) =>
  ({ key, name: key, requires_builder: false, needs_ref: false, ...over }) as Product;

describe("singleWindowProducts", () => {
  it("drops products the API refuses without a second window or a methane reference", () => {
    const dataset = {
      id: "s2",
      products: [
        product("NDVI"),
        product("DNBR", { needs_ref: true }),
        product("CH4_ANOMALY", { requires_builder: true }),
      ],
    } as Dataset;
    expect(singleWindowProducts(dataset).map((p) => p.key)).toEqual(["NDVI"]);
  });

  it("is empty before the catalog loads", () => {
    expect(singleWindowProducts(undefined)).toEqual([]);
  });
});
