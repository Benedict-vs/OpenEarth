import { defineConfig, mergeConfig } from "vite";
import base from "../vite.config";
import { API_PORT, WEB_PORT } from "./ports";

// The production bundle, served with /api proxied to the test API.
export default mergeConfig(
  base,
  defineConfig({
    build: { outDir: "dist-e2e", emptyOutDir: true },
    preview: {
      port: WEB_PORT,
      strictPort: true,
      proxy: { "/api": `http://127.0.0.1:${API_PORT}` },
    },
  }),
);
