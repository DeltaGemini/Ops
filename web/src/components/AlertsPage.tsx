// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, saveText } from "../api";
import { ago, clock, duration } from "../format";
import { findingPlace, groupByRule, hostReportText, portScanText, scannerText, tailscaleText } from "../security";
import type { Alert, Dashboard, Finding, HostReportStatus, Outage, ScannerStatus, SecuritySummary, TailscaleStatus } from "../types";

interface Props {
  data: Dashboard;
}

function alertText(a: Alert): string {
  if (a.kind === "offline") return `${a.node} is offline${a.since ? ` since ${ago(a.since)}` : ""}`;
  if (a.kind === "primary_unreachable")
    return `Primary hub ${a.node} is unreachable${a.since ? `; last check-in ${ago(a.since)}` : ""}${a.error ? ` (${a.error})` : ""}`;
  if (a.kind === "standby_offline") return `Standby hub ${a.node} hasn't checked in since ${ago(a.since ?? null)}`;
  return `${a.node} is running hot: ${Math.round(a.value ?? 0)} °C of ${Math.round(a.max ?? 0)} °C`;
}

/** Hub outages are recorded as "hub:NAME". */
function outageName(node: string): string {
  return node.startsWith("hub:") ? `${node.slice(4)} (hub)` : node;
}

const NETWORK: Record<string, string> = {
  up: "node's network was up",
  down: "node's own network was down",
  unknown: "node's network state unknown",
};

export function AlertsPage({ data }: Props) {
  const [outages, setOutages] = useState<Outage[] | null>(null);
  const [ntfy, setNtfy] = useState<{ configured: boolean; server: string | null } | null>(null);
  const [sends, setSends] = useState(false);
  const [node, setNode] = useState("");
  const [testState, setTestState] = useState<string | null>(null);

  useEffect(() => {
    api.outages(30).then(setOutages).catch(() => setOutages([]));
    api
      .alerts()
      .then((a) => {
        setNtfy(a.ntfy);
        setSends(a.sends_alerts);
      })
      .catch(() => undefined);
  }, [data.generated_at]);

  const shown = useMemo(() => (outages ?? []).filter((o) => !node || o.node === node), [outages, node]);
  const live = data.alerts ?? [];

  async function test() {
    setTestState("Sending…");
    try {
      await api.testAlert();
      setTestState("Sent. Check your ntfy app.");
    } catch (err) {
      setTestState(err instanceof ApiError ? err.message : "Could not send.");
    }
  }

  return (
    <main className="page alerts-page">
      <h1 className="visually-hidden" tabIndex={-1}>
        Alerts
      </h1>
      <section className="group">
        <div className="group-head">
          <h2 className="group-title">Live</h2>
        </div>
        {live.length === 0 ? (
          <p className="panel muted">All nodes are online and within their temperature limits.</p>
        ) : (
          <ul className="alert-list">
            {live.map((a, i) => (
              <li key={i} className="banner" data-tone={a.severity}>
                {alertText(a)}
              </li>
            ))}
          </ul>
        )}
      </section>

      <FindingsSection data={data} />

      <section className="group">
        <div className="group-head">
          <h2 className="group-title">Notifications</h2>
        </div>
        <div className="panel">
          {ntfy === null ? (
            "…"
          ) : ntfy.configured ? (
            <>
              <p>
                Alerts are sent to ntfy on <strong>{ntfy.server}</strong>
                {sends ? "." : ", but only by the primary hub."}
              </p>
              {sends && data.hub.writable && (
                <p>
                  <button className="button small" onClick={test}>
                    Send a test alert
                  </button>{" "}
                  <span role="status">{testState}</span>
                </p>
              )}
            </>
          ) : (
            <p className="muted">
              ntfy is not configured, so alerts are only shown here. Set <code>OPS_NTFY_URL</code> and{" "}
              <code>OPS_NTFY_TOPIC</code> on the hub to get notifications.
            </p>
          )}
        </div>
      </section>

      <section className="group">
        <div className="group-head">
          <h2 className="group-title">Outage history (30 days)</h2>
          <label className="visually-hidden" htmlFor="outage-node">
            Node
          </label>
          <select id="outage-node" value={node} onChange={(e) => setNode(e.target.value)}>
            <option value="">All nodes</option>
            {data.nodes.map((n) => (
              <option key={n.name}>{n.name}</option>
            ))}
            {[...new Set((outages ?? []).map((o) => o.node).filter((n) => n.startsWith("hub:")))].map((n) => (
              <option key={n} value={n}>
                {outageName(n)}
              </option>
            ))}
          </select>
        </div>
        {outages === null ? (
          <p className="panel muted">Loading…</p>
        ) : shown.length === 0 ? (
          <p className="panel muted">No outages recorded.</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Node</th>
                  <th>Started</th>
                  <th>Lasted</th>
                  <th>Seen by</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((o) => (
                  <tr key={o.id} data-open={o.ended_at === null || undefined}>
                    <td>{outageName(o.node)}</td>
                    <td>{clock(o.started_at)}</td>
                    <td>{o.ended_at ? duration(o.ended_at - o.started_at) : "ongoing"}</td>
                    <td>
                      {o.node.startsWith("hub:")
                        ? "the other hub (lost contact)"
                        : o.source === "hub"
                          ? "hub (lost contact)"
                          : `node (${NETWORK[o.local_network ?? "unknown"]})`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </main>
  );
}

const SEVERITY_NAMES: Record<Finding["severity"], string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
};

function FindingRow({ f, canAccept, onAccept }: { f: Finding; canAccept: boolean; onAccept: (f: Finding) => void }) {
  return (
    <li className="finding" data-severity={f.severity} data-accepted={f.accepted || undefined}>
      <div className="finding-head">
        <span className="severity-badge" data-severity={f.severity}>
          {SEVERITY_NAMES[f.severity]}
        </span>
        <strong>{f.title}</strong>
        <span className="muted small">
          {" "}
          {findingPlace(f)}
          {!f.node_online && " (offline; last known settings)"}
          {f.first_seen ? ` · since ${ago(f.first_seen)}` : ""}
          {f.accepted && f.accepted_at ? ` · accepted ${ago(f.accepted_at)}` : ""}
        </span>
      </div>
      <p className="small">{f.detail}</p>
      {f.cves && f.cves.length > 0 && <CveList f={f} />}
      <div className="finding-actions small">
        {f.fix && (
          <a href={f.fix} target="_blank" rel="noreferrer noopener">
            How to fix
          </a>
        )}
        {canAccept && (
          <button className="link-button" onClick={() => onAccept(f)}>
            {f.accepted ? "Undo accept" : "Accept"}
          </button>
        )}
      </div>
    </li>
  );
}

function CveList({ f }: { f: Finding }) {
  const [open, setOpen] = useState(false);
  const cves = f.cves ?? [];
  const more = (f.cve_total ?? cves.length) - cves.length;
  return (
    <div className="small">
      <button className="link-button" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {open ? "Hide" : "Show"} vulnerabilities
      </button>
      {open && (
        <table className="cve-table">
          <thead>
            <tr>
              <th scope="col">Vulnerability</th>
              <th scope="col">Severity</th>
              <th scope="col">Package</th>
              <th scope="col">Installed</th>
              <th scope="col">Fixed in</th>
            </tr>
          </thead>
          <tbody>
            {cves.map((v) => (
              <tr key={`${v.id}|${v.package}`}>
                <td>
                  {v.url ? (
                    <a href={v.url} target="_blank" rel="noreferrer noopener" title={v.title || undefined}>
                      {v.id}
                    </a>
                  ) : (
                    <span title={v.title || undefined}>{v.id}</span>
                  )}
                </td>
                <td>
                  <span className="severity-badge" data-severity={v.severity}>
                    {SEVERITY_NAMES[v.severity as Finding["severity"]] ?? v.severity}
                  </span>
                </td>
                <td>{v.package}</td>
                <td className="mono">{v.installed}</td>
                <td className="mono">{v.fixed || <span className="muted">no fix yet</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open && more > 0 && (
        <p className="muted">
          and {more} more critical or high (the worst {cves.length} are listed, fixable ones first).
        </p>
      )}
    </div>
  );
}

/** Save the vulnerability report as a text file, or open it in a new tab. */
function ExportVulns({ onError }: { onError: (message: string) => void }) {
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      const { text, filename } = await api.vulnerabilityReport();
      saveText(text, filename);
    } catch (err) {
      onError(err instanceof ApiError ? err.message : "Could not make the vulnerability report.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button className="link-button" onClick={save} disabled={busy}>
        {busy ? "Exporting…" : "Export vulnerabilities (.txt)"}
      </button>
      {" · "}
      <a className="link-button" href="/api/v1/security/vulnerabilities.txt?view=true" target="_blank" rel="noopener">
        View
      </a>
    </>
  );
}

function SeverityBar({ s }: { s: SecuritySummary }) {
  const total = s.open || 1;
  const levels = (Object.keys(SEVERITY_NAMES) as Finding["severity"][]).filter((k) => s.by_severity[k]);
  const legend = levels.map((k) => `${s.by_severity[k]} ${SEVERITY_NAMES[k].toLowerCase()}`).join(", ");
  return (
    <>
    <div className="severity-bar" role="img" aria-label={`Open findings: ${legend}`}>
      {(Object.keys(SEVERITY_NAMES) as Finding["severity"][]).map((k) =>
        s.by_severity[k] ? (
          <span
            key={k}
            data-severity={k}
            style={{ flexGrow: s.by_severity[k] / total }}
            title={`${SEVERITY_NAMES[k]}: ${s.by_severity[k]}`}
          >
            {s.by_severity[k]}
          </span>
        ) : null,
      )}
    </div>
    <p className="severity-legend" aria-hidden="true">
      {levels.map((k) => (
        <span key={k} data-severity={k}>
          <span className="legend-dot" /> {s.by_severity[k]} {SEVERITY_NAMES[k].toLowerCase()}
        </span>
      ))}
    </p>
    </>
  );
}

function FindingsSection({ data }: { data: Dashboard }) {
  const [result, setResult] = useState<{
    summary: SecuritySummary;
    items: Finding[];
    scanner: ScannerStatus | null;
    hosts?: HostReportStatus[];
    tailscale?: TailscaleStatus | null;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAccepted, setShowAccepted] = useState(false);
  const [showLow, setShowLow] = useState(false);
  const canAccept = data.hub.writable;

  useEffect(() => {
    api
      .findings()
      .then(setResult)
      .catch(() => setError("Could not load the security findings."));
  }, [data.generated_at]);

  // After Accept, an Undo stays on screen for a while, since accepting
  // takes a finding out of the alerts.
  const [undo, setUndo] = useState<Finding | null>(null);
  useEffect(() => {
    if (!undo) return;
    const t = window.setTimeout(() => setUndo(null), 15000);
    return () => window.clearTimeout(t);
  }, [undo]);

  async function accept(f: Finding) {
    setError(null);
    try {
      await api.acceptFinding(f.id, !f.accepted);
      setUndo(f.accepted ? null : f);
      setResult(await api.findings());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that.");
    }
  }

  const items = result?.items ?? [];
  const open = items.filter((f) => !f.accepted);
  const serious = open.filter((f) => f.severity !== "low");
  const low = open.filter((f) => f.severity === "low");
  const accepted = items.filter((f) => f.accepted);

  return (
    <section className="group">
      <div className="group-head">
        <h2 className="group-title">
          Security findings{result && <span className="muted"> ({open.length} open)</span>}
        </h2>
      </div>
      <div className="panel">
        {result && result.summary.open > 0 && <SeverityBar s={result.summary} />}
        {undo && (
          <p className="undo-note" role="status">
            Accepted: {undo.title}. It no longer counts in alerts.{" "}
            <button className="link-button" onClick={() => accept({ ...undo, accepted: true })}>
              Undo
            </button>
          </p>
        )}
        <p className="muted small">
          Ops checks each running container's settings as its agent reports them (privileges, mounts, capabilities,
          published ports, user, limits), its image for known vulnerabilities, which ports of each node answer
          from elsewhere on the network, and each node's failed logins, pending updates and firewall. Accept a finding you've decided
          to live with: it stays listed but stops alerting. Only critical and high findings count towards the Alerts badge;
          medium and low ones wait here for review.
          {!canAccept && " Accept findings on the hub in control."}
        </p>
        {result && (
          <p className="muted small">
            {scannerText(result.scanner)}{" "}
            {(result.scanner?.scanned ?? 0) > 0 && <ExportVulns onError={setError} />}
          </p>
        )}
        {result && portScanText(result.scanner) && <p className="muted small">{portScanText(result.scanner)}</p>}
        {result && <p className="muted small">{hostReportText(result.hosts)}</p>}
        {result && tailscaleText(result.tailscale) && <p className="muted small">{tailscaleText(result.tailscale)}</p>}
        {error && (
          <p className="banner" data-tone="warning" role="status">
            {error}
          </p>
        )}
        {result === null && !error && <p className="muted">Loading…</p>}
        {open.length > 1 && <ReviewByType open={open} canAccept={canAccept} onDone={async () => setResult(await api.findings())} onError={setError} />}
        {result && items.length === 0 && <p className="muted">No findings.</p>}
        {serious.length > 0 && (
          <ul className="finding-list">
            {serious.map((f) => (
              <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {low.length > 0 && (
          <p>
            <button className="link-button" onClick={() => setShowLow((v) => !v)}>
              {showLow ? "Hide" : "Show"} {low.length} low finding{low.length === 1 ? "" : "s"}
            </button>
          </p>
        )}
        {showLow && (
          <ul className="finding-list">
            {low.map((f) => (
              <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {accepted.length > 0 && (
          <p>
            <button className="link-button" onClick={() => setShowAccepted((v) => !v)}>
              {showAccepted ? "Hide" : "Show"} {accepted.length} accepted
            </button>
          </p>
        )}
        {showAccepted && (
          <ul className="finding-list">
            {accepted.map((f) => (
              <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

/** Open findings grouped by kind, with one button to accept every finding of
 * a kind (for example every container without limits) after a confirm. */
function ReviewByType({
  open,
  canAccept,
  onDone,
  onError,
}: {
  open: Finding[];
  canAccept: boolean;
  onDone: () => Promise<void>;
  onError: (e: string | null) => void;
}) {
  const [shown, setShown] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const groups = useMemo(() => groupByRule(open), [open]);

  async function acceptAll(ids: string[]) {
    setBusy(true);
    onError(null);
    try {
      await api.acceptFindings(ids, true);
      setConfirming(null);
      await onDone();
    } catch (err) {
      onError(err instanceof ApiError ? err.message : "Could not save that.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="review">
      <button className="link-button" aria-expanded={shown} onClick={() => setShown((v) => !v)}>
        {shown ? "Hide review by type" : `Review by type (${groups.length} kind${groups.length === 1 ? "" : "s"})`}
      </button>
      {shown && (
        <table className="review-table">
          <thead>
            <tr>
              <th scope="col">Kind</th>
              <th scope="col">Worst</th>
              <th scope="col">Open</th>
              <th scope="col">
                <span className="visually-hidden">Accept</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => (
              <tr key={g.rule}>
                <th scope="row">{g.label}</th>
                <td>
                  <span className="severity-badge" data-severity={g.severity}>
                    {g.severity}
                  </span>
                </td>
                <td>{g.findings.length}</td>
                <td>
                  {confirming === g.rule ? (
                    <span className="review-confirm">
                      <button
                        className="button primary"
                        disabled={busy}
                        onClick={() => acceptAll(g.findings.map((f) => f.id))}
                      >
                        Accept {g.findings.length}
                      </button>
                      <button className="button" disabled={busy} onClick={() => setConfirming(null)}>
                        Cancel
                      </button>
                    </span>
                  ) : (
                    <button
                      className="button"
                      disabled={!canAccept || busy}
                      title={canAccept ? undefined : "Accept findings on the hub in control"}
                      onClick={() => setConfirming(g.rule)}
                    >
                      Accept all
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {shown && (
        <p className="muted small">
          Accepting keeps the findings listed (under “accepted”) and stops them alerting. New findings of the same kind
          still show up. You can undo each one from the accepted list.
        </p>
      )}
    </div>
  );
}
