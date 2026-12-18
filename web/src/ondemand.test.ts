// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { nodeSummary, reclaimText } from "./components/ImageCleanup";
import { filterLines, lineTime } from "./components/LogDialog";
import type { NodeImages } from "./types";

const base: NodeImages = { node: "node-a", online: true, connected: true, supported: true, read_at: 1, error: null };
const im = (unique: number, size: number, known = true) => ({
  id: "abc",
  tags: [],
  created: 1,
  size,
  unique_size: unique,
  shared_known: known,
  kind: "dangling" as const,
});

describe("image cleanup", () => {
  it("gives a range only when shared layers could go too", () => {
    expect(
      reclaimText({ ...base, unused: [im(300, 400)], reclaim_min: 300, reclaim_max: 400, sizes_exact: true }),
    ).toBe("300 B to 400 B");
    expect(
      reclaimText({ ...base, unused: [im(400, 400)], reclaim_min: 400, reclaim_max: 400, sizes_exact: true }),
    ).toBe("400 B");
    expect(
      reclaimText({ ...base, unused: [im(2e9, 2e9, false)], reclaim_min: 2e9, reclaim_max: 2e9, sizes_exact: false }),
    ).toBe("up to 2.0 GB");
  });

  it("explains nodes with nothing to show", () => {
    expect(nodeSummary({ ...base, supported: false, read_at: null })).toMatch(/too old/);
    expect(nodeSummary({ ...base, connected: false, read_at: null })).toMatch(/Offline/);
    expect(nodeSummary({ ...base, total: 3, unused: [] })).toBe("All 3 images are in use.");
    expect(
      nodeSummary({
        ...base,
        total: 5,
        unused: [im(1e6, 1e6)],
        dangling: 1,
        reclaim_min: 1e6,
        reclaim_max: 1e6,
        sizes_exact: true,
      }),
    ).toBe("1 of 5 images unused (1 untagged); removing them frees 1.0 MB.");
  });
});

describe("log tail", () => {
  it("filters lines without minding case", () => {
    const lines = [
      { stream: "stdout", text: "Started" },
      { stream: "stderr", text: "connection REFUSED" },
    ];
    expect(filterLines(lines, " refused ")).toEqual([lines[1]]);
    expect(filterLines(lines, "")).toBe(lines);
  });

  it("shows the date only for lines from another day", () => {
    const now = new Date(2026, 11, 18, 12, 0, 0);
    const today = new Date(2026, 11, 18, 10, 0, 1).toISOString();
    const earlier = new Date(2026, 11, 17, 10, 0, 1).toISOString();
    expect(lineTime(today, now)).toBe(new Date(today).toLocaleTimeString(undefined, { hour12: false }));
    expect(lineTime(earlier, now).length).toBeGreaterThan(lineTime(today, now).length);
    expect(lineTime(undefined, now)).toBe("");
    expect(lineTime("not a time", now)).toBe("");
  });
});
