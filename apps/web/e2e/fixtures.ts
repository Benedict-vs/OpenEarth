import { expect, test as base, type Page } from "@playwright/test";

const BLANK_STYLE = {
  version: 8,
  sources: {},
  layers: [{ id: "background", type: "background", paint: { "background-color": "#dde3e8" } }],
};

const isLocal = (url: string) => /^(https?:\/\/(localhost|127\.0\.0\.1)[:/]|data:|blob:)/.test(url);

/**
 * `app` is the opened page plus a guard: after every test it fails on an uncaught
 * page error, a failed API call or a request that left the machine. A test that
 * provokes an API failure on purpose names it in `allowedApiError`.
 */
export const test = base.extend<{ allowedApiError: RegExp | null; app: Page }>({
  allowedApiError: [null, { option: true }],
  app: async ({ page, allowedApiError }, provide) => {
    const problems: string[] = [];
    page.on("pageerror", (error) => problems.push(`page error: ${error.message}`));
    page.on("response", (response) => {
      const line = `${response.status()} ${response.request().method()} ${response.url()}`;
      if (response.status() < 400 || allowedApiError?.test(line)) return;
      problems.push(`failed request: ${line}`);
    });
    await page.route(
      (url) => !isLocal(url.href),
      (route) => {
        const url = route.request().url();
        if (url.startsWith("https://tiles.openfreemap.org/styles/")) {
          return route.fulfill({ json: BLANK_STYLE });
        }
        problems.push(`request left the machine: ${url}`);
        return route.abort();
      },
    );
    await page.goto("/");
    await provide(page);
    expect(problems).toEqual([]);
  },
});

export { expect };

export async function openView(page: Page, name: string): Promise<void> {
  await page.getByRole("navigation").getByRole("button", { name, exact: true }).click();
}

/** Record the POST bodies sent to one API path. */
export function recordPosts(page: Page, path: string): Record<string, unknown>[] {
  const bodies: Record<string, unknown>[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === path) {
      bodies.push(request.postDataJSON() as Record<string, unknown>);
    }
  });
  return bodies;
}

/** Resolves once the map has asked for a raster tile of a freshly minted layer. */
export function nextTile(page: Page) {
  return page.waitForResponse((r) => r.url().includes("/fake-ee/tiles/") && r.ok());
}
