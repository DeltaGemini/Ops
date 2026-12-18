// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { countsText, findingPlace, groupByPlace, groupByRule, placeName, hostReportText, matchesContainer, portScanText, scannerText, tailscaleText, trendText } from "./security";
import type { Finding, ScannerStatus } from "./types";

const base: ScannerStatus = {
  workers: [],
  images: 4,
  scanned: 3,
  failed: 1,
  due: 0,
  window: [1, 6],
};

describe("scannerText", () => {
  it("says when no worker is set up", () => {
    expect(scannerText(null)).toMatch(/No scanner worker/);
    expect(scannerText(base)).toMatch(/No scanner worker/);
  });

  it("describes a worker that's working", () => {
    const s = {
      ...base,
      workers: [
        {
          name: "scanner",
          last_seen: 1000,
          scanner: "trivy",
          scanner_version: "0.76.2",
        },
      ],
    };
    const text = scannerText(s, 1060);
    expect(text).toContain(
      "Scanner worker scanner (trivy 0.76.2) last asked for work",
    );
    expect(text).toContain(
      "3 of 4 images scanned, 1 failed (retried every 6 hours).",
    );
    expect(text).toContain("between 01:00 and 06:00");
  });

  it("warns about a stale vulnerability database", () => {
    const now = Date.parse("2026-12-10T00:00:00Z") / 1000;
    const w = { name: "scanner", last_seen: now - 60, db_updated_at: "2026-12-03T00:00:00Z" };
    expect(scannerText({ ...base, workers: [w] }, now)).toMatch(/database was last updated/);
    const fresh = { ...w, db_updated_at: "2026-12-09T12:00:00Z" };
    expect(scannerText({ ...base, workers: [fresh] }, now)).not.toMatch(/database/);
  });

  it("notices a worker gone quiet", () => {
    const s = {
      ...base,
      window: null,
      workers: [{ name: "scanner", last_seen: 1000 }],
    };
    expect(scannerText(s, 1000 + 3600)).toMatch(/hasn't asked for work since/);
    expect(scannerText(s, 1000 + 3600)).toMatch(/rescanned daily\.$/);
    expect(
      scannerText({ ...base, workers: [{ name: "scanner", last_seen: null }] }),
    ).toMatch(/since it started/);
  });
});

describe("findingPlace and portScanText", () => {
  it("names the node alone for node findings", () => {
    expect(findingPlace({ container: "web", node: "node-a" })).toBe("web on node-a");
    expect(findingPlace({ container: "", node: "node-a" }, " · ")).toBe("node-a");
  });

  it("summarises port scans", () => {
    const w = { ...base, workers: [{ name: "scanner", last_seen: 1000 }] };
    expect(portScanText(null)).toBe("");
    expect(portScanText({ ...w, port_scan: false })).toMatch(/switched off/);
    expect(portScanText({ ...w, port_scans: [] })).toMatch(/No node has been port-scanned/);
    const text = portScanText(
      {
        ...w,
        port_scans: [
          { node: "node-a", address: "10.0.0.5", scanned_at: 1000, ok: true, error: null, open: 3, filtered: 0 },
          { node: "node-b", address: "10.0.0.6", scanned_at: 1000, ok: false, error: "no answer", open: 0, filtered: 0 },
        ],
      },
      1000 + 4 * 86400,
    );
    expect(text).toContain("node-a: 3 open");
    expect(text).toContain("out of date");
    expect(text).toContain("node-b: failed");
  });
});

describe("hostReportText", () => {
  it("says when there are none, and summarises each node", () => {
    expect(hostReportText([])).toMatch(/No host reports yet/);
    const text = hostReportText(
      [
        { node: "node-a", collected_at: 1000, source: "executor", problems: [] },
        { node: "node-b", collected_at: 1000, source: "agent", problems: ["failed logins: no journal"] },
      ],
      1000 + 2 * 86400,
    );
    expect(text).toContain("node-a");
    expect(text).toContain("(executor, out of date)");
    expect(text).toContain("1 part unreadable");
  });
});

describe("tailscaleText", () => {
  it("says nothing when Tailscale isn't set up", () => {
    expect(tailscaleText(null)).toBeNull();
    expect(tailscaleText(undefined)).toBeNull();
  });
  it("reports devices and failures", () => {
    const now = Date.now() / 1000;
    expect(tailscaleText({ checked_at: null, ok: null, error: null, devices: 0 })).toMatch(/not checked yet/);
    expect(tailscaleText({ checked_at: now, ok: true, error: null, devices: 3 })).toMatch(/3 devices, checked/);
    expect(tailscaleText({ checked_at: now, ok: false, error: "the OAuth client may not read devices", devices: 3 })).toMatch(
      /failed: the OAuth client may not read devices/,
    );
  });
});

describe("groupByRule", () => {
  const f = (id: string, rule: string, severity: Finding["severity"], accepted = false) =>
    ({ id, rule, severity, accepted }) as Finding;
  it("groups open findings by kind, worst first", () => {
    const groups = groupByRule([
      f("1", "no_limits", "medium"),
      f("2", "no_limits", "medium"),
      f("3", "privileged", "high"),
      f("4", "root_user", "low"),
      f("5", "root_user", "low", true),
      f("6", "made_up_rule", "low"),
    ]);
    expect(groups.map((g) => [g.rule, g.findings.length])).toEqual([
      ["privileged", 1],
      ["no_limits", 2],
      ["made_up_rule", 1],
      ["root_user", 1],
    ]);
    expect(groups[2].label).toBe("Made up rule");
  });
});

describe("groupByPlace", () => {
  const f = (
    id: string,
    node: string,
    container: string,
    rule: string,
    severity: Finding["severity"],
    extra: Partial<Finding> = {},
  ) =>
    ({
      id,
      node,
      container,
      rule,
      severity,
      accepted: false,
      node_online: true,
      key: container ? `container:${node}/${container}` : `node:${node}`,
      ...extra,
    }) as Finding;

  it("groups by container and node, worst and largest first", () => {
    const groups = groupByPlace([
      f("1", "node-a", "web", "no_limits", "medium"),
      f("2", "node-a", "web", "image_cves", "high"),
      f("3", "node-b", "web", "image_cves", "high"),
      f("4", "node-b", "web", "privileged", "high"),
      f("5", "node-a", "", "ssh_failures", "medium"),
      f("6", "node-a", "db", "image_cves", "critical", { accepted: true }),
      f("7", "node-a", "db", "root_user", "low"),
      f("8", "node-b", "cache", "root_user", "low", { accepted: true }),
    ]);
    expect(groups.map((g) => [placeName(g), g.node, g.open.length, g.severity])).toEqual([
      ["web", "node-b", 2, "high"],
      ["web", "node-a", 2, "high"],
      ["node-a (host)", "node-a", 1, "medium"],
      ["db", "node-a", 1, "low"],
      ["cache", "node-b", 0, "low"],
    ]);
    const web = groups[1];
    expect(web.open.map((x) => x.id)).toEqual(["2", "1"]);
    expect(web.kinds).toEqual(["Image vulnerabilities", "No memory or CPU limit"]);
    expect(countsText(web.counts)).toBe("1 high, 1 medium");
    expect(groups[3].accepted.map((x) => x.id)).toEqual(["6"]);
    expect(groups[4].key).toBe("container:node-b/cache");
  });

  it("marks a group on an offline node", () => {
    const [g] = groupByPlace([f("1", "node-a", "web", "privileged", "high", { node_online: false })]);
    expect(g.nodeOnline).toBe(false);
  });

  it("writes nothing for no counts", () => {
    expect(countsText({ critical: 0, high: 0, medium: 0, low: 0 })).toBe("");
  });
});

describe("trendText", () => {
  const d = (day: string, open: number) => ({ day, open, alerting: 0 });
  it("needs two days", () => {
    expect(trendText(undefined)).toBeNull();
    expect(trendText([d("2026-12-10", 3)])).toBeNull();
  });
  it("compares with a week ago", () => {
    const days = [d("2026-12-01", 9), d("2026-12-03", 15), d("2026-12-06", 14), d("2026-12-10", 12)];
    expect(trendText(days)).toBe("12 open findings: 3 fewer than a week ago (15).");
  });
  it("falls back to the oldest day", () => {
    expect(trendText([d("2026-12-08", 1), d("2026-12-10", 2)])).toBe("2 open findings: 1 more than on 2026-12-08 (1).");
    expect(trendText([d("2026-12-09", 1), d("2026-12-10", 1)])).toBe("1 open finding, the same as on 2026-12-09.");
  });
});

describe("matchesContainer", () => {
  it("matches part of a container name, ignoring case and spaces", () => {
    expect(matchesContainer({ container: "web-proxy" }, "PROXY")).toBe(true);
    expect(matchesContainer({ container: "web-proxy" }, "  web ")).toBe(true);
    expect(matchesContainer({ container: "web-proxy" }, "db")).toBe(false);
  });

  it("keeps everything for an empty search and leaves out node findings otherwise", () => {
    expect(matchesContainer({ container: "" }, "")).toBe(true);
    expect(matchesContainer({ container: "" }, "   ")).toBe(true);
    expect(matchesContainer({ container: "" }, "web")).toBe(false);
  });
});
