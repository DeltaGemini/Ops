// SPDX-License-Identifier: AGPL-3.0-or-later
import { ago } from "./format";
import type { ScannerStatus } from "./types";

/** One line about the scanner worker, for the Security findings section. */
export function scannerText(
  s: ScannerStatus | null,
  now = Date.now() / 1000,
): string {
  if (!s || s.workers.length === 0) {
    return "No scanner worker is set up, so images aren't checked for known vulnerabilities yet.";
  }
  const seen = s.workers
    .map((w) => w.last_seen)
    .filter((t): t is number => t !== null)
    .sort((a, b) => b - a)[0];
  const w = s.workers.find((x) => x.last_seen === seen);
  const parts = [
    seen && now - seen < 900
      ? `Scanner worker ${w?.name}${w?.scanner ? ` (${w.scanner} ${w.scanner_version ?? ""}`.trimEnd() + ")" : ""} last asked for work ${ago(seen)}.`
      : seen
        ? `The scanner worker hasn't asked for work since ${ago(seen)}.`
        : "The scanner worker hasn't asked this hub for work since it started.",
    `${s.scanned} of ${s.images} image${s.images === 1 ? "" : "s"} scanned`,
  ];
  let text = parts.join(" ");
  if (s.failed) text += `, ${s.failed} failed (retried every 6 hours)`;
  if (s.due) text += `, ${s.due} waiting`;
  text += ".";
  const db = w?.db_updated_at ? Date.parse(w.db_updated_at) / 1000 : NaN;
  if (!Number.isNaN(db) && now - db > 2 * 86400) {
    text += ` Its vulnerability database was last updated ${ago(db)}: check that the worker can reach the database mirrors.`;
  }
  text += s.window
    ? ` Images are rescanned daily between ${String(s.window[0]).padStart(2, "0")}:00 and ${String(s.window[1] % 24).padStart(2, "0")}:00.`
    : " Images are rescanned daily.";
  return text;
}
