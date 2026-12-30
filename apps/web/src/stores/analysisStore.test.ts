import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiGet, apiPost } from "../api/client";
import { subscribeJob, type JobHandlers } from "../api/sse";
import { isSeriesFor, useAnalysisStore, type RunParams } from "./analysisStore";

vi.mock("../api/client", () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("../api/sse", () => ({ subscribeJob: vi.fn() }));

const PARAMS: RunParams = {
  dataset: "s2",
  product: "NDVI",
  label: "NDVI",
  roi: { kind: "bbox", west: 8, south: 49, east: 9, north: 50 },
  start: "2024-01-01",
  end: "2024-12-31",
};
const point = (date: string, value: number) => ({ date, value, count: 1 });

/** Handlers by job id, as registered with the (mocked) event stream. */
const streams = new Map<string, JobHandlers>();
/** Pending job submissions, resolved by hand so runs can overlap. */
let submits: ((jobId: string) => void)[] = [];

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  streams.clear();
  submits = [];
  useAnalysisStore.getState().reset();
  vi.mocked(subscribeJob).mockImplementation((id, handlers) => {
    streams.set(id, handlers);
    return () => streams.delete(id);
  });
  vi.mocked(apiPost).mockImplementation(
    () => new Promise((resolve) => submits.push((job_id) => resolve({ job_id }))),
  );
  vi.mocked(apiGet).mockResolvedValue({
    points: [point("2024-06-01", 0.5)],
    unit: "",
    display_scale: 1,
    band: "NDVI",
    scale_m: 10,
  });
});

async function start(params: RunParams, coarse: string, fine: string) {
  void useAnalysisStore.getState().run(params);
  const [a, b] = submits.splice(0);
  a!(coarse);
  b!(fine);
  await settle();
}

describe("analysis run", () => {
  it("remembers what the series was run for", async () => {
    await start(PARAMS, "c1", "f1");
    expect(useAnalysisStore.getState().params).toEqual(PARAMS);
  });

  it("a failed coarse preview does not fail the run", async () => {
    await start(PARAMS, "c1", "f1");
    streams.get("c1")!.onError?.({ status: "failed", detail: "coarse failed" });
    expect(useAnalysisStore.getState().status).toBe("running");
    streams.get("f1")!.onDone?.({ status: "succeeded", result: {} });
    await settle();
    expect(useAnalysisStore.getState().status).toBe("done");
    expect(useAnalysisStore.getState().error).toBeNull();
  });

  it("a run superseded while submitting never touches the newer one", async () => {
    void useAnalysisStore.getState().run(PARAMS);
    const [oldCoarse, oldFine] = submits.splice(0);
    await start({ ...PARAMS, product: "NDWI" }, "c2", "f2");
    oldCoarse!("c1");
    oldFine!("f1");
    await settle();
    expect([...streams.keys()]).toEqual(["c2", "f2"]);
    expect(useAnalysisStore.getState().fineJobId).toBe("f2");
  });

  it("a late result of the previous run is dropped", async () => {
    let finishOld!: (value: unknown) => void;
    vi.mocked(apiGet).mockReturnValueOnce(new Promise((resolve) => (finishOld = resolve)));
    await start(PARAMS, "c1", "f1");
    streams.get("f1")!.onDone?.({ status: "succeeded", result: {} });
    await start({ ...PARAMS, product: "NDWI" }, "c2", "f2");
    finishOld({ points: [point("2024-01-01", 99)], unit: "old", display_scale: 1 });
    await settle();
    expect(useAnalysisStore.getState().status).toBe("running");
    expect(useAnalysisStore.getState().fine.size).toBe(0);
  });
});

describe("isSeriesFor", () => {
  it("needs the same product and region", () => {
    const target = { dataset: "s2", product: "NDVI", roi: PARAMS.roi };
    expect(isSeriesFor(PARAMS, target)).toBe(true);
    expect(isSeriesFor(PARAMS, { ...target, product: "NDWI" })).toBe(false);
    expect(isSeriesFor(PARAMS, { ...target, roi: null })).toBe(false);
    expect(isSeriesFor(null, target)).toBe(false);
  });
});
