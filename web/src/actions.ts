// SPDX-License-Identifier: AGPL-3.0-or-later
import { ago } from "./format";
import { nodeId, type NodeName } from "./nodeNames";
import type { ActionRun, OpsAction } from "./types";

/** One line about an action's last run, or why it can't run now. */
export function actionStatus(a: OpsAction, now = Date.now() / 1000, name: NodeName = nodeId): string {
  const last = a.last_run;
  const lastText = last
    ? last.status === "done"
      ? a.kind === "wake"
        ? `Last sent ${ago(last.at, now)} by ${last.node ? name(last.node) : "a node"}.`
        : `Last sent ${ago(last.at, now)}.`
      : `Last try ${ago(last.at, now)} failed: ${last.error ?? "unknown error"}.`
    : "Never run.";
  return a.available ? lastText : `Can't run now: ${a.why_not ?? "no sender is online"}. ${lastText}`;
}

export function runText(r: ActionRun, name: NodeName = nodeId): string {
  const node = r.node ? name(r.node) : "a node";
  if (r.status !== "done") return `${r.name} failed: ${r.error ?? "unknown error"}`;
  if (r.kind === "shutdown") return `${r.name}: ${node} is shutting down${r.note ? ` (${r.note})` : ""}.`;
  if (r.kind === "reboot") return `${r.name}: ${node} is rebooting${r.note ? ` (${r.note})` : ""}. It should be back within a few minutes.`;
  return `${r.name}: wake-up packet sent by ${node}. The machine should start within a minute.`;
}

/** What an action does, in a line. */
export function actionSummary(a: OpsAction, name: NodeName = nodeId): string {
  const node = a.node ? name(a.node) : "";
  if (a.kind === "shutdown") return `Shuts down ${node} through its executor.`;
  if (a.kind === "reboot") return `Reboots ${node} through its executor.`;
  const what = node ? `${node} (${a.mac})` : a.mac;
  return `Wakes ${what} through ${a.broadcast}, sent by ${(a.senders ?? []).map(name).join(", then ")}.`;
}

/** Normalise what the user typed into aa:bb:cc:dd:ee:ff, or null. */
export function normaliseMac(input: string): string | null {
  const m = input.trim().toLowerCase().replace(/-/g, ":");
  return /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/.test(m) && m !== "ff:ff:ff:ff:ff:ff" && m !== "00:00:00:00:00:00" ? m : null;
}
