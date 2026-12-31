import type { Page } from "@playwright/test";
import { expect, openView, test } from "./fixtures";

// The scenes and the plume come from e2e/server.py; the retrieval is the real one.
const TARGET = "2024-07-20";
const CLEAN = "2024-07-10";
const CONTAMINATED = "2024-07-15";
const NO_METADATA = "2024-07-05";
const HINT = /reference itself shows an enhancement/;

const scene = (app: Page, date: string) => app.getByRole("row").filter({ hasText: date });

async function openSite(app: Page): Promise<void> {
  await openView(app, "Methane Lab");
  await app.getByText("Korpezhe, Turkmenistan").click();
  await expect(scene(app, TARGET)).toBeVisible();
}

async function analyze(app: Page, reference: string): Promise<void> {
  await scene(app, TARGET).click();
  await scene(app, reference).getByRole("button", { name: "Pin as reference" }).click();
  await app.getByLabel("Source latitude").fill("38.5");
  await app.getByLabel("Source longitude").fill("54.2");
  await app.getByLabel("Source longitude").press("Enter");
  await app.getByRole("button", { name: "Run analysis" }).click();
  await expect(app.getByText("7/7 · Done")).toBeVisible({ timeout: 20_000 });
  await expect(app.locator(".detection-card.active")).toContainText("t/h");
  await expect(app.getByText(new RegExp(`${reference.replaceAll("-", "")}T`))).toBeVisible();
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
});

test("a reference with its own plume at the source raises the warning", async ({ app }) => {
  await openSite(app);
  await analyze(app, CONTAMINATED);
  await expect(app.getByText(HINT)).toBeVisible();
});
