// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { overlay } from "./live";
import type { Dashboard } from "./types";

const base = {
  nodes: [
    {
      name: "node-a",
      online: true,
      metrics: { collected_at: 100, sources: ["host"], cpu: 10, temps: [], fans: [], disks: [{ mount: "/" }] },
      metrics_at: 100,
      temp: { label: "cpu", value: 40, max: 90, max_source: "sensor" },
    },
    { name: "node-b", online: false, metrics: null, metrics_at: null, temp: null },
  ],
} as unknown as Dashboard;

describe("overlay", () => {
  it("uses a newer live reading, keeping the stored fields it lacks", () => {
    const live = { "node-a": { collected_at: 110, sources: ["host"], cpu: 80, temps: [{ label: "cpu", value: 55, unit: "C" as const }], fans: [], disks: [] } };
    const out = overlay(base, live, 115)!;
    const n = out.nodes[0];
    expect(n.metrics?.cpu).toBe(80);
    expect(n.temp?.value).toBe(55);
    expect(n.metrics_at).toBe(110);
  });
  it("ignores old, stale or offline readings", () => {
    const old = { "node-a": { collected_at: 90, sources: [], cpu: 1, temps: [], fans: [], disks: [] } };
    expect(overlay(base, old, 95)).toBe(base);
    const stale = { "node-a": { collected_at: 110, sources: [], cpu: 1, temps: [], fans: [], disks: [] } };
    expect(overlay(base, stale, 200)).toBe(base);
    const offline = { "node-b": { collected_at: 110, sources: [], cpu: 1, temps: [], fans: [], disks: [] } };
    expect(overlay(base, offline, 111)).toBe(base);
  });
});
