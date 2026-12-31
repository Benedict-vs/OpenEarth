import type { Page } from "@playwright/test";
import { expect, openView, test } from "./fixtures";

// The scenes and the plume come from e2e/server.py; the retrieval is the real one.
const TARGET = "2024-07-20";
const FAINT = "2024-07-06";
const CLEAN = "2024-07-10";
const CONTAMINATED = "2024-07-15";
const CLOUDED = "2024-07-18";
const NO_METADATA = "2024-07-05";
const HINT = /reference itself shows an enhancement/;

const scene = (app: Page, date: string) => app.getByRole("row").filter({ hasText: date });

async function openSite(app: Page): Promise<void> {
  await openView(app, "Methane Lab");
  await app.getByText("Korpezhe, Turkmenistan").click();
  await expect(scene(app, TARGET)).toBeVisible();
}

async function analyze(app: Page, used: string, pin = true, faint = false): Promise<void> {
  await scene(app, faint ? FAINT : TARGET).click();
  if (pin) await scene(app, used).getByRole("button", { name: "Pin as reference" }).click();
  await app.getByLabel("Source latitude").fill("38.5");
  await app.getByLabel("Source longitude").fill("54.2");
  await app.getByLabel("Source longitude").press("Enter");
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.locator(".detection-card.active")).toContainText(faint ? "no plume" : "t/h");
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
  await expect(app.getByText(HINT)).toHaveCount(0);
  await expect(app.getByText("source_not_in_mask")).toHaveCount(0);
  await expect(app.getByText("Visible from (simulated)")).toBeVisible();
  await expect(app.getByText("possible_plume")).toHaveCount(0);
});

test("a plume too faint for the mask is an unconfirmed hint", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLEAN, true, true);
  // Once on the card in the feed, once in the detail.
  await expect(app.getByTitle(/unconfirmed.*not evidence/)).toHaveCount(2);
  await expect(app.getByTitle(/not a detection limit/)).toHaveText("Visible from (simulated)");
});

test("a reference with its own plume at the source raises the warning", async ({ app }) => {
  await openSite(app);
  await analyze(app, CONTAMINATED);
  await expect(app.getByText(HINT)).toBeVisible();
});

test("the automatic choice passes over a clouded reference", async ({ app }) => {
  await openSite(app);
  // The clouded day is nearer, so its metadata ranks it first.
  await analyze(app, CONTAMINATED, false);
  await expect(app.getByText("References rejected")).toBeVisible();
});

test("a pinned clouded reference is used but raises the warning", async ({ app }) => {
  await openSite(app);
  await analyze(app, CLOUDED);
  await expect(
    app.getByTitle(/looks different in the reference and the target/).first(),
  ).toBeVisible();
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
  await expect(section).toContainText("not independent evidence");
  await expect(section.getByRole("link", { name: "CC-BY-NC-SA 4.0" })).toBeVisible();
});
