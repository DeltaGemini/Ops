// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";

// The version this dashboard was built as; it notices when the hub runs another.
const pkg = JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8")) as { version: string };

// During development, API calls go to a hub running locally.
const hub = process.env.OPS_DEV_HUB ?? "http://127.0.0.1:8080";

export default defineConfig({
  plugins: [react()],
  define: { __OPS_WEB_VERSION__: JSON.stringify(pkg.version) },
  build: { outDir: "dist", sourcemap: false, assetsInlineLimit: 0 },
  server: { proxy: { "/api": hub } },
  test: { environment: "node" },
});
