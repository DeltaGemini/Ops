// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { ago, inTime, when } from "./format";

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
