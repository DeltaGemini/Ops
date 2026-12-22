// SPDX-License-Identifier: AGPL-3.0-or-later
import { ago } from "./format";
import { nodeId, type NodeName } from "./nodeNames";
import type { Finding, FindingsDay, HostReportStatus, ScannerStatus, TailscaleStatus } from "./types";

/** One line about the scanner worker, for the Security findings section. */
export function scannerText(
  s: ScannerStatus | null,
  now = Date.now() / 1000,
): string {
  if (!s || s.workers.length === 0) {
    return (
      "No scanner worker is set up, so images aren't checked for known vulnerabilities yet. To add one, see " +
      "“Image vulnerabilities (scanner worker, optional)” in the deploy guide (docs/deploy.md)."
    );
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
export function findingPlace(f: Pick<Finding, "container" | "node">, sep = " on ", name: NodeName = nodeId): string {
  return f.container ? `${f.container}${sep}${name(f.node)}` : name(f.node);
}

/** One line about the nightly port scans of the nodes. */
export function portScanText(s: ScannerStatus | null, now = Date.now() / 1000, name: NodeName = nodeId): string {
  if (!s || s.workers.length === 0) return "";
  if (s.port_scan === false) return "Port scans of the nodes are switched off (OPS_PORT_SCAN=off).";
  const scans = s.port_scans ?? [];
  if (scans.length === 0) {
    return "No node has been port-scanned yet: the worker scans each node's LAN address once it has finished the images (worker 0.7 or later).";
  }
  const parts = scans.map((p) => {
    const when = p.scanned_at ? ago(p.scanned_at) : "never";
    if (!p.ok) return `${name(p.node)}: failed ${when} (${p.error ?? "no answer"})`;
    const stale = p.scanned_at && now - p.scanned_at > 3 * 86400 ? ", out of date" : "";
    return `${name(p.node)}: ${p.open} open, ${when}${stale}`;
  });
  return `Port scans from the worker: ${parts.join("; ")}.`;
}

/** One line about the host reports (failed logins, updates, firewall). */
export function hostReportText(hosts: HostReportStatus[] | undefined, now = Date.now() / 1000, name: NodeName = nodeId): string {
  if (!hosts || hosts.length === 0) {
    return "No host reports yet: nodes with an executor (0.7 or later) send one every 6 hours, as do agents running directly on the host.";
  }
  const parts = hosts.map((h) => {
    const when = h.collected_at ? ago(h.collected_at) : "never";
    const stale = h.collected_at && now - h.collected_at > 86400 ? ", out of date" : "";
    const gaps = h.problems.length ? `, ${h.problems.length} part${h.problems.length === 1 ? "" : "s"} unreadable` : "";
    const disks = h.disks ? `, ${h.disks} drive${h.disks === 1 ? "" : "s"} checked` : "";
    const hidden = h.disks_unreadable?.length ? `, no SMART from ${h.disks_unreadable.join(", ")}` : "";
    return `${name(h.node)} ${when} (${h.source === "executor" ? "executor" : "agent"}${disks}${hidden}${gaps}${stale})`;
  });
  return `Host reports: ${parts.join("; ")}.`;
}

export function tailscaleText(ts: TailscaleStatus | null | undefined): string | null {
  if (!ts) return null;
  if (!ts.checked_at) return "Tailscale: not checked yet (every 4 hours, from the hub in control).";
  if (!ts.ok) return `Tailscale: the last check ${ago(ts.checked_at)} failed: ${ts.error ?? "unknown error"}.`;
  return `Tailscale: ${ts.devices} device${ts.devices === 1 ? "" : "s"}, checked ${ago(ts.checked_at)}.`;
}

const RULE_LABELS: Record<string, string> = {
  privileged: "Privileged containers",
  docker_socket: "Docker socket mounted",
  host_mount: "Host folders mounted",
  cap_add: "Added capabilities",
  host_network: "Host network",
  host_pid: "Host process namespace",
  host_ipc: "Host IPC namespace",
  unconfined: "Security profile switched off",
  root_user: "Running as root",
  no_limits: "No memory or CPU limit",
  all_interfaces: "Ports open on every interface",
  open_ports: "Ports reachable on the network",
  firewall_bypass: "Ports that skip the firewall",
  rpcbind: "rpcbind reachable",
  image_cves: "Image vulnerabilities",
  ssh_failures: "Failed logins",
  pending_updates: "Pending system updates",
  reboot_required: "Reboot required",
  disk_failing: "Failing drives",
  disk_errors: "Drive errors",
  disk_worn: "Worn-out SSDs",
  dashboard_plain_http: "Dashboard on plain HTTP",
  dashboard_cert_expiry: "Dashboard certificate expiring",
  dashboard_cert_expired: "Dashboard certificate expired",
  dashboard_cert_unreadable: "Dashboard certificate unreadable",
  tailscale_key_expiry: "Tailscale keys expiring",
  tailscale_key_expired: "Tailscale keys expired",
  tailscale_unauthorized: "Tailscale devices awaiting approval",
  tailscale_update: "Tailscale updates available",
  tailscale_stale_device: "Tailscale devices not seen lately",
};

/** A readable name for a kind of finding. */
export function ruleLabel(rule: string): string {
  if (RULE_LABELS[rule]) return RULE_LABELS[rule];
  const words = rule.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const ORDER: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3 };

export interface RuleGroup {
  rule: string;
  label: string;
  /** The worst severity among them. */
  severity: Finding["severity"];
  findings: Finding[];
}

/** Open findings grouped by kind, worst kinds first, then the largest. */
export function groupByRule(findings: Finding[]): RuleGroup[] {
  const groups = new Map<string, Finding[]>();
  for (const f of findings) {
    if (f.accepted) continue;
    groups.set(f.rule, [...(groups.get(f.rule) ?? []), f]);
  }
  return [...groups.entries()]
    .map(([rule, list]) => ({
      rule,
      label: ruleLabel(rule),
      severity: list.reduce((w, f) => (ORDER[f.severity] < ORDER[w] ? f.severity : w), list[0].severity),
      findings: list,
    }))
    .sort((a, b) => ORDER[a.severity] - ORDER[b.severity] || b.findings.length - a.findings.length || a.label.localeCompare(b.label));
}

export type SeverityCounts = Record<Finding["severity"], number>;

/** Every finding about one container, or about one node itself. */
export interface PlaceGroup {
  key: string;
  node: string;
  /** Empty for findings about the node itself. */
  container: string;
  /** The worst severity among the open findings (among all when none is open). */
  severity: Finding["severity"];
  /** Open findings, worst first. */
  open: Finding[];
  accepted: Finding[];
  /** Open findings per severity. */
  counts: SeverityCounts;
  /** The kinds of open finding, worst first, each once. */
  kinds: string[];
  nodeOnline: boolean;
}

const LEVELS: Finding["severity"][] = ["critical", "high", "medium", "low"];

function worst(list: Finding[]): Finding["severity"] {
  return list.reduce((w, f) => (ORDER[f.severity] < ORDER[w] ? f.severity : w), list[0].severity);
}

/** Findings grouped by container (or by node, for findings about a node
 * itself): groups with open findings first, worst first, then the most
 * critical, the most high and so on, then by name. */
export function groupByPlace(findings: Finding[]): PlaceGroup[] {
  const groups = new Map<string, Finding[]>();
  for (const f of findings) {
    const key = `${f.node}\u0000${f.container}`;
    groups.set(key, [...(groups.get(key) ?? []), f]);
  }
  const bySeverity = (a: Finding, b: Finding) =>
    ORDER[a.severity] - ORDER[b.severity] || ruleLabel(a.rule).localeCompare(ruleLabel(b.rule));
  return [...groups.values()]
    .map((list) => {
      const open = list.filter((f) => !f.accepted).sort(bySeverity);
      const counts = { critical: 0, high: 0, medium: 0, low: 0 } as SeverityCounts;
      for (const f of open) counts[f.severity] += 1;
      return {
        key: list[0].key || `${list[0].node}/${list[0].container}`,
        node: list[0].node,
        container: list[0].container,
        severity: worst(open.length ? open : list),
        open,
        accepted: list.filter((f) => f.accepted),
        counts,
        kinds: [...new Set(open.map((f) => ruleLabel(f.rule)))],
        nodeOnline: list.every((f) => f.node_online !== false),
      };
    })
    .sort(
      (a, b) =>
        Number(a.open.length === 0) - Number(b.open.length === 0) ||
        ORDER[a.severity] - ORDER[b.severity] ||
        LEVELS.reduce((d, level) => d || b.counts[level] - a.counts[level], 0) ||
        placeName(a).localeCompare(placeName(b)) ||
        a.node.localeCompare(b.node),
    );
}

/** Whether a finding's container name contains the search text, ignoring
 * case and surrounding spaces. An empty search matches every finding; any
 * other search leaves out findings about a node itself. */
export function matchesContainer(f: Pick<Finding, "container">, query: string): boolean {
  const q = query.trim().toLowerCase();
  return !q || f.container.toLowerCase().includes(q);
}

/** A group's name: the container, or "node (host)". */
export function placeName(g: Pick<PlaceGroup, "container" | "node">, name: NodeName = nodeId): string {
  return g.container || `${name(g.node)} (host)`;
}

/** "1 critical, 2 high" from per-severity counts; "" when all are zero. */
export function countsText(counts: SeverityCounts): string {
  return LEVELS.filter((level) => counts[level])
    .map((level) => `${counts[level]} ${level}`)
    .join(", ");
}

/** "12 open findings; 15 a week ago." from the daily counts, or null
 * before there is a day to compare with. */
export function trendText(days: FindingsDay[] | undefined): string | null {
  if (!days || days.length < 2) return null;
  const last = days[days.length - 1];
  const weekAgo = new Date(`${last.day}T12:00:00`);
  weekAgo.setDate(weekAgo.getDate() - 7);
  const target = isoDay(weekAgo);
  const before = days.filter((d) => d.day <= target).pop() ?? days[0];
  const open = `${last.open} open finding${last.open === 1 ? "" : "s"}`;
  const when = before.day === target ? "a week ago" : `on ${before.day}`;
  if (before.open === last.open) return `${open}, the same as ${when}.`;
  const change = last.open - before.open;
  return `${open}: ${Math.abs(change)} ${change > 0 ? "more" : "fewer"} than ${when} (${before.open}).`;
}

function isoDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
