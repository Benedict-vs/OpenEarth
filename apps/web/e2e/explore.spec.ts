import type { Page } from "@playwright/test";
import { expect, nextTile, recordPosts, test } from "./fixtures";

const NDVI = "Normalized Difference Vegetation Index";

async function addLayer(app: Page, product: string): Promise<void> {
  await app.getByRole("combobox", { name: "Product" }).selectOption(product);
  await app.getByRole("button", { name: "Add layer" }).click();
}

const pickRoi = (app: Page) =>
  app.getByTitle(/^ROI presets and saved AOIs/).selectOption("Heidelberg (Germany)");

test("a layer is minted once and drawn; its controls never re-mint it", async ({ app }) => {
  const mints = recordPosts(app, "/api/tiles");
  const tile = nextTile(app);
  await addLayer(app, "NDVI");
  await tile;
  const row = app.getByRole("listitem").filter({ hasText: NDVI });
  await expect(row.locator(".legend")).toBeVisible();
  expect(mints).toHaveLength(1);

  await row.getByRole("slider").fill("0.4");
  await row.getByTitle("Hide layer").click();
  await row.getByTitle("Show layer").click();
  await app.waitForTimeout(500);
  expect(mints).toHaveLength(1);

  await row.getByTitle("Remove layer").click();
  await expect(app.getByText("No layers yet")).toBeVisible();
});

test("inspecting a pixel reports its value", async ({ app }) => {
  const tile = nextTile(app);
  await addLayer(app, "NDVI");
  await tile;
  await app.getByRole("button", { name: /Inspect pixel value/ }).click();
  await app.getByRole("region", { name: "Map" }).click();
  await expect(app.locator(".maplibregl-popup")).toContainText("0.42");
});

test("a two-window comparison sends its reference window", async ({ app }) => {
  const mints = recordPosts(app, "/api/tiles");
  await pickRoi(app);
  await addLayer(app, "DNBR");
  await expect(app.getByLabel("Reference start")).toBeVisible();
  await expect.poll(() => mints.length).toBe(1);
  expect(mints[0]).toMatchObject({ product: "DNBR", ref: { start: expect.any(String) } });
});

test("a time series runs over the region and offers its CSV", async ({ app }) => {
  await pickRoi(app);
  await addLayer(app, "NDVI");
  await app.getByTitle("Expand").click();
  await app.getByRole("button", { name: "Run", exact: true }).click();
  await expect(app.locator(".stat-card").first()).toBeVisible();
  const [download] = await Promise.all([
    app.waitForEvent("download"),
    app.getByRole("link", { name: "Export CSV" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/\.csv$/);
});

test("GeoTIFF export finishes and downloads", async ({ app }) => {
  await pickRoi(app);
  await addLayer(app, "NDVI");
  await app.getByTitle("Export…").click();
  const dialog = app.getByRole("dialog");
  await dialog.getByRole("button", { name: "Export GeoTIFF" }).click();
  const [download] = await Promise.all([
    app.waitForEvent("download"),
    dialog.getByRole("link", { name: "Download GeoTIFF" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/\.tiff?$/);
});

test("a workspace restores its layers", async ({ app }) => {
  const name = `Browser test ${test.info().repeatEachIndex}`;
  app.on("dialog", (dialog) => void dialog.accept(name));
  await addLayer(app, "NDVI");
  await expect(app.locator(".legend")).toBeVisible();
  await app.getByRole("button", { name: /Workspaces/ }).click();
  await app.getByRole("button", { name: /Save as/ }).click();
  await expect.poll(async () => (await app.request.get("/api/workspaces")).text()).toContain(name);

  await app.reload();
  await expect(app.getByText("No layers yet")).toBeVisible();
  await app.getByRole("button", { name: /Workspaces/ }).click();
  const tile = nextTile(app);
  await app.locator(".workspace-load", { hasText: name }).click();
  await tile;
  await expect(app.getByRole("listitem").filter({ hasText: NDVI })).toBeVisible();
});

test.describe("when Earth Engine fails", () => {
  test.use({ allowedApiError: /^502 POST .*\/api\/tiles$/ });

  test("the layer shows the reason", async ({ app }) => {
    await app.route("**/api/tiles", (route) =>
      route.fulfill({ status: 502, json: { detail: "Earth Engine quota exceeded" } }),
    );
    await addLayer(app, "NDVI");
    await expect(app.getByText("Earth Engine quota exceeded")).toBeVisible();
  });
});
