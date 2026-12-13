// SPDX-License-Identifier: AGPL-3.0-or-later
/** When this browser last had the dashboard open, for "Since your last visit". */

const KEY = "ops.lastVisit";
/** Away for less than this, nothing is shown. */
export const AWAY_SECONDS = 15 * 60;

export function readLastVisit(storage: Pick<Storage, "getItem"> = window.localStorage): number | null {
  try {
    const n = Number(storage.getItem(KEY));
    return Number.isFinite(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

export function markVisit(now = Date.now() / 1000, storage: Pick<Storage, "setItem"> = window.localStorage): void {
  try {
    storage.setItem(KEY, String(Math.round(now)));
  } catch {
    // Private mode or storage full: the card just doesn't appear.
  }
}

/** Whether to ask what changed: only after a real absence. */
export function wasAway(last: number | null, now = Date.now() / 1000): last is number {
  return last !== null && now - last >= AWAY_SECONDS;
}

/** "2 outages · 3 updates · 1 failed · 4 new findings". */
export function timelineSummary(events: { kind: string; tone: string; title: string }[]): string {
  const count = (pred: (e: { kind: string; tone: string }) => boolean) => events.filter(pred).length;
  const parts: string[] = [];
  const off = count((e) => e.kind === "offline");
  const jobs = count((e) => e.kind === "job" && e.tone !== "critical");
  const failed = count((e) => e.tone === "critical" && (e.kind === "job" || e.kind === "action"));
  const findings = events
    .filter((e) => e.kind === "findings")
    .reduce((n, e) => n + (Number.parseInt(e.title, 10) || 0), 0);
  const actions = count((e) => e.kind === "action" && e.tone !== "critical");
  if (off) parts.push(`${off} outage${off === 1 ? "" : "s"}`);
  if (jobs) parts.push(`${jobs} update or container job${jobs === 1 ? "" : "s"}`);
  if (actions) parts.push(`${actions} action${actions === 1 ? "" : "s"}`);
  if (failed) parts.push(`${failed} failed`);
  if (findings) parts.push(`${findings} new finding${findings === 1 ? "" : "s"}`);
  return parts.join(" · ");
}
