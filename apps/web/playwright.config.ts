import { defineConfig } from "@playwright/test";
import { API_PORT, WEB_PORT } from "./e2e/ports";

/**
 * Browser tests: the built web app against the real API with Earth Engine replaced
 * (`e2e/server.py`). Offline, no credentials. Run with `pnpm --dir apps/web e2e`.
 */
export default defineConfig({
  testDir: "e2e",
  outputDir: "test-results",
  forbidOnly: true,
  // No retries: a test that only passes sometimes is a bug to find, not to hide.
  retries: 0,
  workers: 2,
  timeout: 30_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    actionTimeout: 10_000,
    baseURL: `http://localhost:${WEB_PORT}`,
    viewport: { width: 1440, height: 900 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    // MapLibre needs WebGL; CI machines have no GPU.
    launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] },
  },
  webServer: [
    {
      command: `uv run --no-sync python e2e/server.py --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/catalog`,
      timeout: 90_000,
      reuseExistingServer: false,
    },
    {
      command:
        "pnpm exec vite build --config e2e/vite.config.ts --logLevel warn && " +
        "pnpm exec vite preview --config e2e/vite.config.ts",
      url: `http://localhost:${WEB_PORT}`,
      timeout: 90_000,
      reuseExistingServer: false,
    },
  ],
});
