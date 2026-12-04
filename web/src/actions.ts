// SPDX-License-Identifier: AGPL-3.0-or-later
import { ago } from "./format";
import type { ActionRun, OpsAction } from "./types";

/** One line about an action's last run, or why it can't run now. */
export function actionStatus(a: OpsAction, now = Date.now() / 1000): string {
  const last = a.last_run;
  const lastText = last
    ? last.status === "done"
      ? `Last sent ${ago(last.at, now)} by ${last.node}.`
      : `Last try ${ago(last.at, now)} failed: ${last.error ?? "unknown error"}.`
    : "Never run.";
  return a.available ? lastText : `Can't run now: ${a.why_not ?? "no sender is online"}. ${lastText}`;
}

export function runText(r: ActionRun): string {
  return r.status === "done"
    ? `${r.name}: wake-up packet sent by ${r.node}. The machine should start within a minute.`
    : `${r.name} failed: ${r.error ?? "unknown error"}`;
}

/** Normalise what the user typed into aa:bb:cc:dd:ee:ff, or null. */
export function normaliseMac(input: string): string | null {
  const m = input.trim().toLowerCase().replace(/-/g, ":");
  return /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/.test(m) && m !== "ff:ff:ff:ff:ff:ff" && m !== "00:00:00:00:00:00" ? m : null;
}
