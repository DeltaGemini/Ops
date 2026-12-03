// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { scannerText } from "./security";
import type { ScannerStatus } from "./types";

const base: ScannerStatus = {
  workers: [],
  images: 4,
  scanned: 3,
  failed: 1,
  due: 0,
  window: [1, 6],
};

describe("scannerText", () => {
  it("says when no worker is set up", () => {
    expect(scannerText(null)).toMatch(/No scanner worker/);
    expect(scannerText(base)).toMatch(/No scanner worker/);
  });

  it("describes a worker that's working", () => {
    const s = {
      ...base,
      workers: [
        {
          name: "scanner",
          last_seen: 1000,
          scanner: "trivy",
          scanner_version: "0.76.2",
        },
      ],
    };
    const text = scannerText(s, 1060);
    expect(text).toContain(
      "Scanner worker scanner (trivy 0.76.2) last asked for work",
    );
    expect(text).toContain(
      "3 of 4 images scanned, 1 failed (retried every 6 hours).",
    );
    expect(text).toContain("between 01:00 and 06:00");
  });

  it("warns about a stale vulnerability database", () => {
    const now = Date.parse("2026-12-10T00:00:00Z") / 1000;
    const w = { name: "scanner", last_seen: now - 60, db_updated_at: "2026-12-03T00:00:00Z" };
    expect(scannerText({ ...base, workers: [w] }, now)).toMatch(/database was last updated/);
    const fresh = { ...w, db_updated_at: "2026-12-09T12:00:00Z" };
    expect(scannerText({ ...base, workers: [fresh] }, now)).not.toMatch(/database/);
  });

  it("notices a worker gone quiet", () => {
    const s = {
      ...base,
      window: null,
      workers: [{ name: "scanner", last_seen: 1000 }],
    };
    expect(scannerText(s, 1000 + 3600)).toMatch(/hasn't asked for work since/);
    expect(scannerText(s, 1000 + 3600)).toMatch(/rescanned daily\.$/);
    expect(
      scannerText({ ...base, workers: [{ name: "scanner", last_seen: null }] }),
    ).toMatch(/since it started/);
  });
});
