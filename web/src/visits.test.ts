// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { AWAY_SECONDS, markVisit, readLastVisit, timelineSummary, wasAway } from "./visits";

function store() {
  const m = new Map<string, string>();
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
}

describe("visits", () => {
  it("remembers the last visit", () => {
    const s = store();
    expect(readLastVisit(s)).toBeNull();
    markVisit(1000.4, s);
    expect(readLastVisit(s)).toBe(1000);
  });
  it("asks only after a real absence", () => {
    expect(wasAway(null, 5000)).toBe(false);
    expect(wasAway(5000 - AWAY_SECONDS + 1, 5000)).toBe(false);
    expect(wasAway(5000 - AWAY_SECONDS, 5000)).toBe(true);
  });
  it("sums up the events", () => {
    expect(
      timelineSummary([
        { kind: "offline", tone: "warning", title: "node-b went offline" },
        { kind: "online", tone: "healthy", title: "node-b came back" },
        { kind: "job", tone: "healthy", title: "2 containers updated" },
        { kind: "job", tone: "critical", title: "Update failed for 1 of 1 container" },
        { kind: "findings", tone: "info", title: "3 new security findings" },
        { kind: "findings", tone: "info", title: "1 new security finding" },
      ]),
    ).toBe("1 outage · 1 update or container job · 1 failed · 4 new findings");
  });
});
