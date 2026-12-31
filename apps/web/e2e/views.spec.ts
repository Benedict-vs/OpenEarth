import { expect, nextTile, openView, recordPosts, test } from "./fixtures";

test("Compare draws both sides and re-mints only the side that changed", async ({ app }) => {
  const mints = recordPosts(app, "/api/tiles");
  const drawn = new Set<string>(); // the minted layers whose tiles a map has loaded
  app.on("response", (response) => {
    const layer = /\/fake-ee\/tiles\/(\d+)\//.exec(response.url())?.[1];
    if (layer && response.ok()) drawn.add(layer);
  });
  await openView(app, "Compare");
  await expect.poll(() => drawn.size).toBe(2);
  expect(mints).toHaveLength(2);
  await app.getByRole("button", { name: "Independent" }).click();
  await app
    .locator(".compare-layer-picker")
    .first()
    .getByRole("combobox")
    .last()
    .selectOption("NDWI");
  await expect.poll(() => drawn.size).toBe(3);
  expect(mints).toHaveLength(3);
  expect(mints[2]).toMatchObject({ product: "NDWI" });
  await expect(app.getByRole("alert")).toHaveCount(0);
});

test("Timelapse renders, encodes and plays a movie, then deletes it", async ({ app }) => {
  test.setTimeout(60_000);
  await app.getByTitle(/^ROI presets and saved AOIs/).selectOption("Heidelberg (Germany)");
  await openView(app, "Timelapse");
  await app.getByRole("button", { name: "Draft", exact: true }).click();
  await app.getByRole("tab", { name: /Renders/ }).click();
  await expect(app.getByText("succeeded")).toBeVisible({ timeout: 45_000 });
  const [download] = await Promise.all([
    app.waitForEvent("download"),
    app.getByRole("link", { name: "Movie", exact: true }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/\.mp4$/);

  await app.getByTitle("Play this render's frames on the Explore map").click();
  await expect(app.getByTitle("Stop playback")).toBeVisible();

  await openView(app, "Timelapse");
  await app.getByRole("tab", { name: /Renders/ }).click();
  await app.getByRole("button", { name: /^Delete / }).click();
  await app.getByRole("button", { name: "Confirm?" }).click();
  await expect(app.getByText("No renders yet")).toBeVisible();
});

test("a click on a Timelapse setting's name leaves the setting alone", async ({ app }) => {
  await openView(app, "Timelapse");
  await app.getByText("Advanced — every knob").click();
  for (const [name, choice] of [
    ["Cadence", "Interval"],
    ["Smoothing", "4×"],
    ["Format", "GIF"],
    ["Composite", "Clearest"],
    ["Cloud gaps", "Show"],
    ["Deflicker", "Off"],
    ["Fallback source", "Off"],
  ] as const) {
    const field = app.locator(".cut-field, .cut-fld").filter({ hasText: name });
    const button = field.getByRole("button", { name: choice, exact: true });
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await field.getByText(name, { exact: true }).click();
    await expect(button, name).toHaveAttribute("aria-pressed", "true");
  }
});

test("Embeddings draws change and clusters", async ({ app }) => {
  await openView(app, "Embeddings");
  const tile = nextTile(app);
  await app.getByRole("button", { name: "Change", exact: true }).click();
  await tile;
  await expect(app.locator(".embed-legend")).toBeVisible();
  // The active mode's own button keeps its layer.
  await app.getByRole("button", { name: "Change", exact: true }).click();
  await expect(app.locator(".embed-legend")).toBeVisible();
  await app.getByRole("button", { name: "Clusters", exact: true }).click();
  await app.getByRole("button", { name: "Cluster this view" }).click();
  await expect(app.getByText(/clusters \(arbitrary labels\)/)).toBeVisible();
  await expect(app.getByText(/CC-BY 4\.0/)).toBeVisible();
});

test("Settings reports the API and model state", async ({ app }) => {
  await openView(app, "Settings");
  await expect(app.getByText("API version")).toBeVisible();
  await expect(app.getByText("not available", { exact: true })).toBeVisible();
});
