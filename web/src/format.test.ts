// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { ago, checkProgress, inTime, listTags, when } from "./format";

describe("relative times", () => {
  const now = 1_000_000;
  it("says how long until a time", () => {
    expect(inTime(now + 5 * 3600 + 600, now)).toBe("in 5 h 10 min");
    expect(inTime(now + 10, now)).toBe("any moment now");
    expect(inTime(now - 100, now)).toBe("any moment now");
  });
  it("shows recent times as ago and older ones as a date", () => {
    expect(when(now - 7200, now)).toBe(ago(now - 7200, now));
    expect(when(now - 2 * 86400, now)).not.toContain("ago");
  });
});

describe("listTags", () => {
  it("joins with commas and a last 'and'", () => {
    expect(listTags([])).toBe("");
    expect(listTags(["v2"])).toBe("v2");
    expect(listTags(["v2", "v1"])).toBe("v2 and v1");
    expect(listTags(["v3", "v2", "v1"])).toBe("v3, v2 and v1");
  });
});

describe("update check progress", () => {
  it("counts images checked once the total is known", () => {
    expect(checkProgress({ done: 12, total: 40 })).toBe(" (12 of 40)");
    expect(checkProgress({ done: 0, total: 0 })).toBe("");
    expect(checkProgress(null)).toBe("");
    expect(checkProgress(undefined)).toBe("");
  });
});
