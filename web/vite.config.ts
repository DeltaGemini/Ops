// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// During development, API calls go to a hub running locally.
const hub = process.env.OPS_DEV_HUB ?? "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", sourcemap: false, assetsInlineLimit: 0 },
  server: { proxy: { "/api": hub } },
  test: { environment: "node" },
});
