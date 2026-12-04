// SPDX-License-Identifier: AGPL-3.0-or-later
import { ago } from "./format";
import type { Finding, HostReportStatus, ScannerStatus, TailscaleStatus } from "./types";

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

/** Where a finding is: "container on node", or just the node. */
export function findingPlace(f: Pick<Finding, "container" | "node">, sep = " on "): string {
  return f.container ? `${f.container}${sep}${f.node}` : f.node;
}

/** One line about the nightly port scans of the nodes. */
export function portScanText(s: ScannerStatus | null, now = Date.now() / 1000): string {
  if (!s || s.workers.length === 0) return "";
  if (s.port_scan === false) return "Port scans of the nodes are switched off (OPS_PORT_SCAN=off).";
  const scans = s.port_scans ?? [];
  if (scans.length === 0) {
    return "No node has been port-scanned yet: the worker scans each node's LAN address once it has finished the images (worker 0.7 or later).";
  }
  const parts = scans.map((p) => {
    const when = p.scanned_at ? ago(p.scanned_at) : "never";
    if (!p.ok) return `${p.node}: failed ${when} (${p.error ?? "no answer"})`;
    const stale = p.scanned_at && now - p.scanned_at > 3 * 86400 ? ", out of date" : "";
    return `${p.node}: ${p.open} open, ${when}${stale}`;
  });
  return `Port scans from the worker: ${parts.join("; ")}.`;
}

/** One line about the host reports (failed logins, updates, firewall). */
export function hostReportText(hosts: HostReportStatus[] | undefined, now = Date.now() / 1000): string {
  if (!hosts || hosts.length === 0) {
    return "No host reports yet: nodes with an executor (0.7 or later) send one every 6 hours, as do agents running directly on the host.";
  }
  const parts = hosts.map((h) => {
    const when = h.collected_at ? ago(h.collected_at) : "never";
    const stale = h.collected_at && now - h.collected_at > 86400 ? ", out of date" : "";
    const gaps = h.problems.length ? `, ${h.problems.length} part${h.problems.length === 1 ? "" : "s"} unreadable` : "";
    return `${h.node} ${when} (${h.source === "executor" ? "executor" : "agent"}${gaps}${stale})`;
  });
  return `Host reports: ${parts.join("; ")}.`;
}

export function tailscaleText(ts: TailscaleStatus | null | undefined): string | null {
  if (!ts) return null;
  if (!ts.checked_at) return "Tailscale: not checked yet (every 4 hours, from the hub in control).";
  if (!ts.ok) return `Tailscale: the last check ${ago(ts.checked_at)} failed: ${ts.error ?? "unknown error"}.`;
  return `Tailscale: ${ts.devices} device${ts.devices === 1 ? "" : "s"}, checked ${ago(ts.checked_at)}.`;
}
