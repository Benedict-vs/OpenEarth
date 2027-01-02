import type { Page } from "@playwright/test";
import { expect, openView, recordPosts, test } from "./fixtures";

// The scenes and the plume come from e2e/server.py; the retrieval is the real one.
const TARGET = "2024-07-20";
const FAINT = "2024-07-06";
/** No plume, but ground that changed in patches, one of them at the source. */
const WET_GROUND = "2024-07-08";
const CLEAN = "2024-07-10";
const CONTAMINATED = "2024-07-15";
const CLOUDED = "2024-07-18";
const NO_METADATA = "2024-07-05";
const FLARE = "2024-07-12";
const GROUND = "Looks like ground, not gas";
const SOURCE = { lat: "38.5", lon: "54.2" };
/** 3 km west of the plume: upwind, so nothing can be there. */
const FAR_SOURCE = { lat: "38.5", lon: "54.166" };

const scene = (app: Page, date: string) => app.getByRole("row").filter({ hasText: date });

async function openSite(app: Page): Promise<void> {
  await openView(app, "Methane Lab");
  await app.getByText("Korpezhe, Turkmenistan").click();
  await expect(scene(app, TARGET)).toBeVisible();
}

const warnings = (app: Page) => app.getByRole("list", { name: "Warnings" });

const RANGE_NOTE = /UNEP's rate from the same image is in this range in two of three cases/;

interface RunOptions {
  target?: string;
  pin?: boolean;
  source?: typeof SOURCE | null;
  outcome?: string;
}

async function analyze(app: Page, used: string, options: RunOptions = {}): Promise<void> {
  const { target = TARGET, pin = true, source = SOURCE, outcome = "t/h" } = options;
  await scene(app, target).click();
  if (pin) await scene(app, used).getByRole("button", { name: "Pin as reference" }).click();
  if (source) {
    await app.getByLabel("Source latitude").fill(source.lat);
    await app.getByLabel("Source longitude").fill(source.lon);
    await app.getByLabel("Source longitude").press("Enter");
  }
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.locator(".detection-card.active")).toContainText(outcome);
  await expect(app.getByText(new RegExp(`${used.replaceAll("-", "")}T`))).toBeVisible();
}

test("scene search skips a scene without metadata and lists the rest", async ({ app }) => {
  await openSite(app);
  await expect(scene(app, CLEAN)).toBeVisible();
  await expect(scene(app, CONTAMINATED)).toBeVisible();
  await expect(scene(app, NO_METADATA)).toHaveCount(0);
});

test("a plume is quantified at its source, without a warning on a clean reference", async ({
  app,
}) => {
  await openSite(app);
  await analyze(app, CLEAN);
  await expect(app.getByText("Visible from (simulated)")).toBeVisible();
  // Under the rate, not only on hover, and in the feed too, in place of the ±.
  await expect(app.getByText(RANGE_NOTE)).toBeVisible();
  await expect(app.getByRole("row", { name: /^Q \(median\)/ })).not.toContainText("±");
  await expect(app.locator(".detection-card.active")).toContainText(/\d t\/h \([\d.]+–[\d.]+\)/);
  await expect(app.getByTitle(/in brackets: where UNEP's rate/)).toBeVisible();
  await expect(warnings(app)).toHaveCount(0);
  await expect(app.locator(".flag-tag")).toHaveCount(0);
});

test("the panel says what a source point changes", async ({ app }) => {
  await openSite(app);
  await scene(app, TARGET).click();
  await expect(app.getByText(/strongest blob anywhere in the area/)).toBeVisible();
  await expect(
    app.getByText(/Away from a source point, or without one, changed ground can still give a/),
  ).toBeVisible();
  await app.getByLabel("Source latitude").fill(SOURCE.lat);
  await app.getByLabel("Source longitude").fill(SOURCE.lon);
  await app.getByLabel("Source longitude").press("Enter");
  await expect(app.getByText(/separate test decides whether a plume starts/)).toBeVisible();
});

test("a plume too faint for the mask rule is found at its source", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLEAN, { target: FAINT });
  await expect(warnings(app)).toHaveCount(0);
  await expect(app.getByText(/No plume detected/)).toHaveCount(0);
});

test("changed ground at the source gets a note and no rate", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLEAN, { target: WET_GROUND, outcome: "no plume" });
  await expect(app.getByRole("list", { name: "Notes" })).toContainText(
    /does not look like a plume that starts there, so no rate is given/,
  );
  await expect(warnings(app)).toHaveCount(0);
  await expect(app.getByTitle(/not a detection limit/)).toHaveText("Visible from (simulated)");
});

test("the same changed ground is marked when no source is given", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLEAN, { target: WET_GROUND, source: null });
  await expect(app.getByRole("list", { name: "Notes" })).toHaveCount(0);
  // The range was measured at known sources only.
  await expect(app.getByText(RANGE_NOTE)).toHaveCount(0);
  await expect(app.getByRole("row", { name: /^Q \(median\)/ })).toContainText("±");
});

test("a run that marks nothing has no warning about the ground", async ({ app }) => {
  await openSite(app);
  // Without a source, and with a plume in the comparison image only.
  await analyze(app, CONTAMINATED, { target: FAINT, source: null, outcome: "no plume" });
  await expect(app.getByText(/No plume detected/)).toBeVisible();
  await expect(warnings(app)).toHaveCount(0);
  await expect(app.locator(".detection-card.active .flag-tag")).toHaveCount(0);
});

for (const [what, used, source, label, reason] of [
  ["a mark far from the source", CLEAN, FAR_SOURCE, "Not at your source", "does not touch"],
  ["a clouded reference", CLOUDED, SOURCE, "Comparison image unusable", "looks different"],
  [
    "a mark that also stands out on the reference",
    CONTAMINATED,
    null,
    GROUND,
    "also stands out in the comparison image",
  ],
] as const) {
  test(`${what} raises the plain warning “${label}”`, async ({ app }) => {
    await openSite(app);
    await analyze(app, used, { source });
    const warning = warnings(app).getByRole("listitem").filter({ hasText: label });
    await expect(warning).toContainText(reason);
    const tags = app.locator(".detection-card.active .flag-tag");
    await expect(tags.filter({ hasText: label })).toHaveCount(1);
    // The clouded half also changed its brightness; the other scenes have one fault each.
    if (used !== CLOUDED) await expect(tags).toHaveCount(1);
  });
}

test("a flare next to the source is a note, not a warning", async ({ app }) => {
  await openSite(app);
  await analyze(app, FLARE);
  await expect(app.getByRole("list", { name: "Notes" })).toContainText(
    /Burning gas flares.*in the comparison image, the nearest \d+ m from the source/,
  );
  await expect(warnings(app)).toHaveCount(0);
  await expect(app.locator(".detection-card.active .flag-tag")).toHaveCount(0);
});

test("the feed is filtered by warning", async ({ app }) => {
  await openSite(app);
  await analyze(app, CONTAMINATED, { source: null });
  await analyze(app, CLEAN);
  const doubtful = app.locator(".detection-card").filter({ hasText: GROUND });
  const clean = app.locator(".detection-card.active");
  await expect(clean).toBeVisible();
  await app.getByRole("button", { name: /Filter/ }).click();
  const chip = app.getByRole("button", { name: new RegExp(GROUND) });
  await chip.click(); // only these
  await expect(doubtful.first()).toBeVisible();
  await expect(clean).toHaveCount(0);
  await chip.click(); // hide these
  await expect(doubtful).toHaveCount(0);
  await expect(clean).toBeVisible();
});

test("the automatic reference is a composite, and unpinning a scene goes back to it", async ({
  app,
}) => {
  const runs = recordPosts(app, "/api/methane/analyze");
  const floors: (string | null)[] = [];
  app.on("request", (r) => {
    const url = new URL(r.url());
    if (url.pathname.endsWith("/noise-floor")) floors.push(url.searchParams.get("reference_mode"));
  });
  await openSite(app);
  await expect(app.getByText(/median of the 5 of 5 plume-free scenes here/)).toBeVisible();
  const composite = app.getByRole("radio", { name: /Composite/ });
  await expect(composite).toBeChecked();
  await scene(app, TARGET).click();
  await scene(app, CLEAN).getByRole("button", { name: "Pin as reference" }).click();
  await expect(app.getByRole("radio", { name: "Single scene" })).toBeChecked();
  await expect(app.getByText(/median of the 4 of 5 plume-free scenes here/)).toBeVisible();
  expect(floors).toEqual(["composite", "single"]); // each kind of reference has its own
  await app.getByRole("button", { name: "use auto" }).click();
  await expect(composite).toBeChecked();

  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.locator(".detection-card.active")).toContainText("t/h");
  // Five days qualify by their metadata; the clouded one is seen only in its pixels.
  await expect(app.getByText("Composite — median of 4 same-orbit scenes.")).toBeVisible();
  await expect(app.getByText(/^Left out, because clouded.*: 20240718$/)).toBeVisible();
  expect(runs[0]).toMatchObject({ reference_mode: "composite", reference_scene_id: null });
});

test("a Sentinel-2C scene is analysed like the others, against its own days", async ({ app }) => {
  await openSite(app);
  await app.getByRole("button", { name: "+1 yr" }).click();
  const target = scene(app, "2025-07-20");
  await expect(target).toContainText("S2C");
  await target.click();
  await app.getByLabel("Source latitude").fill(SOURCE.lat);
  await app.getByLabel("Source longitude").fill(SOURCE.lon);
  await app.getByLabel("Source longitude").press("Enter");
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.locator(".detection-card.active")).toContainText("t/h");
  await expect(app.getByText("Composite — median of 3 same-orbit scenes.")).toBeVisible();
  await expect(app.getByRole("list", { name: "Notes" })).toContainText(/^Sentinel-2C image\./);
  await expect(warnings(app)).toHaveCount(0);
});

test("a single Sentinel-2C image has a note without the numbers of the test", async ({ app }) => {
  await openSite(app);
  await app.getByRole("button", { name: "+1 yr" }).click();
  await scene(app, "2025-07-20").click();
  await app.getByRole("button", { name: "MBSP", exact: true }).click();
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  const notes = app.getByRole("list", { name: "Notes" });
  await expect(notes).toContainText(/^Sentinel-2C image\..*\(MBSP\).*has not been tested/);
});

test("a 2C day pinned for a 2A image is allowed, and both places say so", async ({ app }) => {
  await openSite(app);
  await app.getByRole("button", { name: "+1 yr" }).click();
  const target = scene(app, "2025-07-25");
  await expect(target).toContainText("S2A");
  await target.click();
  await scene(app, "2025-07-10").getByRole("button", { name: "Pin as reference" }).click();
  await expect(app.locator(".ref-warnings")).toContainText("a 2C day is never chosen");
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.getByText(/^Taken by Sentinel-2C, not by the target's/)).toBeVisible();
  await expect(app.getByText(/^Sentinel-2C image\./)).toHaveCount(0);
});

test("the automatic single choice passes over a clouded reference", async ({ app }) => {
  await openSite(app);
  await app.getByRole("radio", { name: "Single scene" }).check();
  // The clouded day is nearer, so its metadata ranks it first.
  await analyze(app, CONTAMINATED, { pin: false });
  await expect(app.getByText("References rejected")).toBeVisible();
  await expect(app.getByText(/^Left out, because clouded.*: 20240718$/)).toBeVisible();
});

test("a run with too few usable days says so and names the days it left out", async ({ app }) => {
  await openSite(app);
  // Against a clouded target every day fails: the nearest is as good as any, with a warning.
  await analyze(app, TARGET, { target: CLOUDED, pin: false });
  await expect(app.getByText(/three usable days among the five nearest/)).toBeVisible();
  await expect(app.getByText(/^Single scene \(auto-selected\)/)).toBeVisible();
  await expect(app.getByText(/^Left out, because clouded.*: (\d{8}, ){3}\d{8}$/)).toBeVisible();
  await expect(warnings(app).filter({ hasText: "Comparison image unusable" })).toHaveCount(1);
});

test("a pinned clouded reference is used all the same", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLOUDED);
  await expect(app.getByText("References rejected")).toHaveCount(0);
});

test("a UNEP source opens as a site, and UNEP's plume is compared on the same image", async ({
  app,
}) => {
  await openView(app, "Methane Lab");
  await app.getByLabel(/UNEP sources/).check();
  await expect(app.getByText("CC-BY-NC-SA")).toBeVisible();
  // Without a site the map is centred on the source.
  const map = app.getByTestId("lab-map");
  const card = app.getByRole("dialog", { name: "UNEP source" });
  await expect(async () => {
    const box = (await map.boundingBox())!;
    await map.click({ position: { x: box.width / 2, y: box.height / 2 } });
    await expect(card).toBeVisible({ timeout: 500 });
  }).toPass({ timeout: 10_000 });
  await expect(card).toContainText("2 published plumes, 2023-07-20 to 2024-07-20, median 5.5 t/h");
  await card.getByRole("button", { name: "Use as source point" }).click();

  await expect(app.locator(".site-item.active")).toHaveText(/UNEP source 38.5000, 54.2000/);
  await expect(app.getByLabel("Source latitude")).toHaveValue(/^38\.50*$/);
  await scene(app, TARGET).click();
  await scene(app, CLEAN).getByRole("button", { name: "Pin as reference" }).click();
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });

  const section = app.getByTestId("unep-section");
  await expect(section).toContainText("Our mask overlaps the plume UNEP published.");
  await expect(section).toContainText("6.5 ± 1.5 t/h");
  await expect(section.getByRole("row", { name: /^Our rate/ })).toContainText(
    /\d t\/h \([\d.]+–[\d.]+\)/,
  );
  await expect(section).toContainText("not independent evidence");
  await expect(section.getByRole("link", { name: "CC-BY-NC-SA 4.0" })).toBeVisible();
});

test("a double click on Run analysis starts one job", async ({ app }) => {
  const runs = recordPosts(app, "/api/methane/analyze");
  // A slow answer keeps the gap between the click and the running job open.
  await app.route("**/api/methane/analyze", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500));
    await route.continue();
  });
  await openSite(app);
  await scene(app, TARGET).click();
  await app.getByRole("button", { name: "Run analysis" }).dblclick();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  expect(runs).toHaveLength(1);
});

test("leaving the Lab while a run is being submitted does not allow a second one", async ({
  app,
}) => {
  const runs = recordPosts(app, "/api/methane/analyze");
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await app.route("**/api/methane/analyze", async (route) => {
    await held;
    await route.continue();
  });
  await openSite(app);
  await scene(app, TARGET).click();
  await app.getByRole("button", { name: "Run analysis" }).click();
  await openView(app, "Explore");
  await openView(app, "Methane Lab");
  await expect(app.getByRole("button", { name: "Running…" })).toBeDisabled();
  release();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  expect(runs).toHaveLength(1);
});

/** The centre of the Lab map, where the fake plume and UNEP source lie, and a spot beside them. */
async function mapSpots(app: Page) {
  const map = app.getByTestId("lab-map");
  const box = (await map.boundingBox())!;
  return {
    map,
    centre: { x: box.width / 2, y: box.height / 2 },
    beside: { x: 5, y: box.height - 60 },
  };
}

test("an EMIT plume opens a readable popup", async ({ app }) => {
  await openSite(app);
  await app.getByLabel(/EMIT plumes/).check();
  const { map, centre } = await mapSpots(app);
  const popup = map.locator(".emit-popup");
  await expect(async () => {
    await map.click({ position: centre });
    await expect(popup).toBeVisible({ timeout: 500 });
  }).toPass({ timeout: 10_000 });
  await expect(popup).toContainText("Max enhancement: 1234 ppm·m");
  // As light as the rest of the app's text, on the app's dark popup.
  const text = await app.locator("body").evaluate((el) => getComputedStyle(el).color);
  await expect(popup).toHaveCSS("color", text);
});

for (const [overlay, card] of [
  [/EMIT plumes/, ".emit-popup"],
  [/UNEP sources/, ".unep-card"],
] as const) {
  test(`placing the source point works over the overlay ${overlay.source}`, async ({ app }) => {
    await openSite(app);
    await app.getByLabel(overlay).check();
    const { map, centre, beside } = await mapSpots(app);
    const canvas = map.locator("canvas").first();
    await expect(async () => {
      await map.hover({ position: beside });
      await map.hover({ position: centre });
      await expect(canvas).toHaveCSS("cursor", "pointer", { timeout: 500 });
    }).toPass({ timeout: 10_000 });

    await app.getByRole("button", { name: "Pick on map" }).click();
    await map.hover({ position: centre });
    await expect(canvas).toHaveCSS("cursor", "crosshair");
    await map.hover({ position: beside });
    await expect(canvas).toHaveCSS("cursor", "crosshair");
    await map.click({ position: centre });
    await expect(app.getByLabel("Source latitude")).toHaveValue(/^38\./);
    await expect(app.locator(card)).toHaveCount(0);
  });
}

/** By its warning: the feed has no fixed order for runs that finish within one second. */
const otherDetection = (app: Page) =>
  app.locator(".detection-card:not(.active)").filter({ hasText: GROUND }).first();

test.describe("when a check of one detection fails", () => {
  test.use({ allowedApiError: /^502 POST .*\/(emit-match|validate)$/ });

  test("its error does not follow to the next detection", async ({ app }) => {
    await app.route(/\/api\/methane\/detections\/[^/]+\/(emit-match|validate)$/, (route) =>
      route.fulfill({ status: 502, json: { detail: "check unavailable" } }),
    );
    await openSite(app);
    await analyze(app, CONTAMINATED, { source: null });
    await expect(warnings(app)).toContainText(GROUND);
    await analyze(app, CLEAN);
    await expect(warnings(app)).toHaveCount(0);
    await app.getByRole("button", { name: "Match EMIT" }).click();
    await app.getByRole("button", { name: "Validate", exact: true }).click();
    await expect(app.getByText("check unavailable")).toHaveCount(2);

    // The other detection is already loaded, so the panel stays mounted.
    await otherDetection(app).click();
    await expect(warnings(app)).toContainText(GROUND);
    await expect(app.getByText("check unavailable")).toHaveCount(0);
  });

  test("its waiting state does not follow either", async ({ app }) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    await app.route(/\/api\/methane\/detections\/[^/]+\/validate$/, async (route) => {
      await held;
      await route.fulfill({ status: 502, json: { detail: "check unavailable" } });
    });
    await openSite(app);
    await analyze(app, CONTAMINATED, { source: null });
    await expect(warnings(app)).toContainText(GROUND);
    await analyze(app, CLEAN);
    await expect(warnings(app)).toHaveCount(0);
    await app.getByRole("button", { name: "Validate", exact: true }).click();
    await expect(app.getByRole("button", { name: "Matching…" })).toBeDisabled();
    await otherDetection(app).click();
    await expect(warnings(app)).toContainText(GROUND);
    await expect(app.getByRole("button", { name: "Validate", exact: true })).toBeEnabled();
    release();
  });
});
