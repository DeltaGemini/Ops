// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { linePath, segments, VIEW_H } from "./chart";

describe("linePath", () => {
  it("scales the maximum to the top and zero to the bottom", () => {
    const d = linePath([[0, 0], [10, 100]], 100, 0, 10, 10);
    expect(d).toBe(`M0.0,${(VIEW_H - 4).toFixed(1)}L600.0,4.0`);
  });

  it("breaks the line across gaps", () => {
    const pts: [number, number][] = [[0, 50], [30, 50], [60, 50], [600, 50], [630, 50]];
    expect(segments(linePath(pts, 100, 0, 700, 30))).toBe(2);
  });

  it("draws nothing without a maximum", () => {
    expect(linePath([[0, 10]], null, 0, 10, 10)).toBe("");
  });

  it("clamps values above the maximum", () => {
    const d = linePath([[0, 500]], 100, 0, 10, 10);
    const y = Number(d.split(",")[1]);
    expect(y).toBeGreaterThanOrEqual(0);
  });
});
