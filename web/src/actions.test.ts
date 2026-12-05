// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { actionStatus, actionSummary, normaliseMac, runText } from "./actions";
import type { OpsAction } from "./types";

const base: OpsAction = {
  id: "wake-desktop",
  name: "Wake desktop",
  kind: "wake",
  icon: null,
  mac: "aa:bb:cc:00:11:22",
  broadcast: "255.255.255.255",
  senders: ["node-a", "node-b"],
  available: true,
  why_not: null,
  last_run: null,
};

describe("actions", () => {
  it("normalises MAC addresses", () => {
    expect(normaliseMac(" AA-BB-CC-00-11-22 ")).toBe("aa:bb:cc:00:11:22");
    expect(normaliseMac("aa:bb:cc")).toBeNull();
    expect(normaliseMac("ff:ff:ff:ff:ff:ff")).toBeNull();
  });
  it("describes the last run and why an action can't run", () => {
    const now = 1_800_000_000;
    expect(actionStatus(base, now)).toBe("Never run.");
    const done = { ...base, last_run: { action: base.id, name: base.name, at: now - 30, by: "admin", node: "node-a", status: "done" as const, error: null } };
    expect(actionStatus(done, now)).toMatch(/Last sent just now by node-a/);
    const off = { ...base, available: false, why_not: "node-a is offline; node-b is offline" };
    expect(actionStatus(off, now)).toMatch(/^Can't run now: node-a is offline/);
    expect(runText({ ...done.last_run, status: "failed", error: "no executor" })).toMatch(/failed: no executor/);
  });
});

describe("power actions", () => {
  it("describes and reports shutdown and reboot", () => {
    const a = { id: "r", name: "Reboot node-a", kind: "reboot" as const, icon: null, node: "node-a", available: true, why_not: null, last_run: null };
    expect(actionSummary(a)).toBe("Reboots node-a through its executor.");
    const run = { action: "r", name: "Reboot node-a", kind: "reboot" as const, at: 0, by: "admin", node: "node-a", status: "done" as const, error: null, note: "rebooting in 5 seconds" };
    expect(runText(run)).toContain("node-a is rebooting (rebooting in 5 seconds)");
    expect(runText({ ...run, status: "refused", error: "power_control is off" })).toBe("Reboot node-a failed: power_control is off");
  });
});

describe("wake actions that name a node", () => {
  it("say which node they wake", () => {
    const a = { id: "w", name: "Wake node-b", kind: "wake" as const, icon: null, mac: "aa:bb:cc:00:11:22", broadcast: "255.255.255.255", senders: ["node-a"], node: "node-b", available: true, why_not: null, last_run: null };
    expect(actionSummary(a)).toBe("Wakes node-b (aa:bb:cc:00:11:22) through 255.255.255.255, sent by node-a.");
    expect(actionSummary({ ...a, node: null })).toMatch(/^Wakes aa:bb:cc:00:11:22 through/);
  });
});
