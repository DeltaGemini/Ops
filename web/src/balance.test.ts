// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { balancedColumns } from "./balance";

describe("balancedColumns", () => {
  it("puts tiles in one row when they fit", () => {
    expect(balancedColumns(3, 3)).toBe(3);
    expect(balancedColumns(3, 5)).toBe(3);
  });
  it("never leaves a lone tile on the last row", () => {
    expect(balancedColumns(3, 2)).toBe(2); // 2 + 1, the last tile spans the row…
    expect(balancedColumns(4, 3)).toBe(2); // …but 4 at 3 wide shows 2 + 2
    expect(balancedColumns(6, 4)).toBe(3); // 3 + 3
    expect(balancedColumns(9, 4)).toBe(3); // 3 + 3 + 3
  });
  it("spreads counts with no good divisor evenly", () => {
    expect(balancedColumns(7, 4)).toBe(4); // 4 + 3
    expect(balancedColumns(11, 6)).toBe(6); // 6 + 5
  });
  it("keeps the normal grid for nothing", () => {
    expect(balancedColumns(0, 3)).toBeNull();
  });
});
