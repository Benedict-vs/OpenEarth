import { describe, expect, it } from "vitest";
import { pointBBox, viewportBBox, wrapLon } from "./geo";

describe("pointBBox", () => {
  it("is centred on the point", () => {
    const b = pointBBox(8.68, 49.41, 100);
    expect((b.west + b.east) / 2).toBeCloseTo(8.68, 10);
    expect((b.south + b.north) / 2).toBeCloseTo(49.41, 10);
  });

  it("widens longitude by 1/cos(lat)", () => {
    // At 60° latitude cos = 0.5, so the longitude span is twice the latitude span.
    const b = pointBBox(0, 60, 100);
    const lonSpan = b.east - b.west;
    const latSpan = b.north - b.south;
    expect(lonSpan / latSpan).toBeCloseTo(2, 6);
  });

  it("scales linearly with pixel size and half-width", () => {
    const small = pointBBox(0, 0, 100);
    const big = pointBBox(0, 0, 1000);
    expect(big.east - big.west).toBeCloseTo((small.east - small.west) * 10, 6);

    const wide = pointBBox(0, 0, 100, 20);
    expect(wide.north - wide.south).toBeCloseTo((small.north - small.south) * 2, 6);
  });
});

describe("wrapLon", () => {
  it("brings longitudes from repeated worlds back into range", () => {
    expect(wrapLon(8.68)).toBeCloseTo(8.68, 10);
    expect(wrapLon(368.68)).toBeCloseTo(8.68, 10);
    expect(wrapLon(-190)).toBeCloseTo(170, 10);
    expect(wrapLon(-551)).toBeCloseTo(169, 10);
  });
});

describe("viewportBBox", () => {
  it("leaves an ordinary view alone and shifts one from the next world", () => {
    const view = { west: 8, south: 49, east: 9, north: 50 };
    expect(viewportBBox(view)).toEqual(view);
    expect(viewportBBox({ ...view, west: 368, east: 369 })).toEqual(view);
  });

  it("cuts a view across the date line on its centre's side", () => {
    const b = viewportBBox({ west: 170, south: -5, east: 184, north: 5 });
    expect(b).toEqual({ west: 170, south: -5, east: 180, north: 5 });
    const c = viewportBBox({ west: 176, south: -5, east: 190, north: 5 });
    expect(c).toEqual({ west: -180, south: -5, east: -170, north: 5 });
  });

  it("clamps a zoomed-out view to the globe", () => {
    const b = viewportBBox({ west: -300, south: -95, east: 300, north: 95 });
    expect(b).toEqual({ west: -180, south: -90, east: 180, north: 90 });
  });
});
