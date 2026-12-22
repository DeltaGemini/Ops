// SPDX-License-Identifier: AGPL-3.0-or-later
/** Security findings on the Alerts page: severity bar, findings grouped by container (or a flat list), CVEs by
 * package, export, and review by type. */
import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "../api";
import { useNodeName } from "../nodeNames";
import {
  groupByPlace,
  groupByRule,
  hostReportText,
  matchesContainer,
  portScanText,
  ruleLabel,
  scannerText,
  tailscaleText,
  trendText,
} from "../security";
import type {
  AcceptOptions,
  Dashboard,
  Finding,
  FindingsDay,
  HostReportStatus,
  ScannerStatus,
  SecuritySummary,
  TailscaleStatus,
} from "../types";
import { AcceptForm, ExportVulns, FindingRow, PlaceRow, SeverityBar } from "./FindingParts";

const VIEW_KEY = "ops.findings.view";

function readView(): "container" | "list" {
  try {
    return window.localStorage.getItem(VIEW_KEY) === "list" ? "list" : "container";
  } catch {
    return "container";
  }
}

export function FindingsSection({ data }: { data: Dashboard }) {
  const nodeName = useNodeName();
  const [result, setResult] = useState<{
    summary: SecuritySummary;
    items: Finding[];
    scanner: ScannerStatus | null;
    hosts?: HostReportStatus[];
    tailscale?: TailscaleStatus | null;
    trend?: FindingsDay[];
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAccepted, setShowAccepted] = useState(false);
  const [showLow, setShowLow] = useState(false);
  const [nodeFilter, setNodeFilter] = useState("");
  const [ruleFilter, setRuleFilter] = useState("");
  const [containerSearch, setContainerSearch] = useState("");
  const [view, setView] = useState<"container" | "list">(readView);
  const [showQuiet, setShowQuiet] = useState(false);
  const canAccept = data.hub.writable;

  function chooseView(v: "container" | "list") {
    setView(v);
    try {
      window.localStorage.setItem(VIEW_KEY, v);
    } catch {
      // Private browsing: the choice lasts until the page is reloaded.
    }
  }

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

  async function accept(f: Finding, opts?: AcceptOptions) {
    setError(null);
    try {
      await api.acceptFinding(f.id, !f.accepted, opts);
      setUndo(f.accepted ? null : f);
      setResult(await api.findings());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that.");
    }
  }

  const all = useMemo(() => result?.items ?? [], [result]);
  const nodes = useMemo(() => [...new Set(all.map((f) => f.node))].sort((a, b) => a.localeCompare(b)), [all]);
  const rules = useMemo(
    () => [...new Set(all.map((f) => f.rule))].map((r) => [r, ruleLabel(r)]).sort((a, b) => a[1].localeCompare(b[1])),
    [all],
  );
  const hasContainers = useMemo(() => all.some((f) => f.container), [all]);
  const filtering = Boolean(nodeFilter || ruleFilter || containerSearch.trim());
  const items = useMemo(
    () =>
      all.filter(
        (f) =>
          (!nodeFilter || f.node === nodeFilter) &&
          (!ruleFilter || f.rule === ruleFilter) &&
          matchesContainer(f, containerSearch),
      ),
    [all, nodeFilter, ruleFilter, containerSearch],
  );
  const openAll = all.filter((f) => !f.accepted).length;
  const trend = trendText(result?.trend);
  const open = items.filter((f) => !f.accepted);
  const serious = open.filter((f) => f.severity !== "low");
  const low = open.filter((f) => f.severity === "low");
  const accepted = items.filter((f) => f.accepted);
  const places = useMemo(() => groupByPlace(items), [items]);
  const busyPlaces = places.filter((g) => g.open.length > 0);
  const quietPlaces = places.filter((g) => g.open.length === 0);

  return (
    <section className="group">
      <div className="group-head">
        <h2 className="group-title">
          Security findings{result && <span className="muted"> ({openAll} open)</span>}
        </h2>
      </div>
      <div className="panel">
        {result && result.summary.open > 0 && <SeverityBar s={result.summary} />}
        {trend && <p className="muted small">{trend}</p>}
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
        {result && portScanText(result.scanner) && <p className="muted small">{portScanText(result.scanner, undefined, nodeName)}</p>}
        {result && <p className="muted small">{hostReportText(result.hosts, undefined, nodeName)}</p>}
        {result && tailscaleText(result.tailscale) && <p className="muted small">{tailscaleText(result.tailscale)}</p>}
        {error && (
          <p className="banner" data-tone="warning" role="status">
            {error}
          </p>
        )}
        {result === null && !error && <p className="muted">Loading…</p>}
        {result && all.length > 0 && (
          <div className="finding-filters small" role="group" aria-label="Filter findings">
            <div className="segmented" role="group" aria-label="Show findings">
              <button type="button" aria-pressed={view === "container"} onClick={() => chooseView("container")}>
                By container
              </button>
              <button type="button" aria-pressed={view === "list"} onClick={() => chooseView("list")}>
                All findings
              </button>
            </div>
            {hasContainers && (
              <input
                type="search"
                className="finding-search"
                placeholder="Search containers"
                aria-label="Show only containers whose name contains"
                autoComplete="off"
                spellCheck={false}
                maxLength={100}
                value={containerSearch}
                onChange={(e) => setContainerSearch(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") setContainerSearch("");
                }}
              />
            )}
            {nodes.length > 1 && (
              <label>
                Node
                <select value={nodeFilter} onChange={(e) => setNodeFilter(e.target.value)}>
                  <option value="">All</option>
                  {nodes.map((n) => (
                    <option key={n} value={n}>
                      {nodeName(n)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {rules.length > 1 && (
              <label>
                Kind
                <select value={ruleFilter} onChange={(e) => setRuleFilter(e.target.value)}>
                  <option value="">All</option>
                  {rules.map(([r, label]) => (
                    <option key={r} value={r}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {filtering && (
              <span className="muted">
                Showing {items.length} of {all.length}.{" "}
                <button
                  className="link-button"
                  onClick={() => {
                    setNodeFilter("");
                    setRuleFilter("");
                    setContainerSearch("");
                  }}
                >
                  Show all
                </button>
              </span>
            )}
          </div>
        )}
        {open.length > 1 && <ReviewByType open={open} canAccept={canAccept} onDone={async () => setResult(await api.findings())} onError={setError} />}
        {result && items.length === 0 && <p className="muted">{filtering ? "No findings match." : "No findings."}</p>}
        {view === "container" && busyPlaces.length > 0 && (
          <ul className="place-list">
            {busyPlaces.map((g) => (
              <PlaceRow key={g.key} g={g} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {view === "container" && quietPlaces.length > 0 && (
          <p>
            <button className="link-button" onClick={() => setShowQuiet((v) => !v)} aria-expanded={showQuiet}>
              {showQuiet ? "Hide" : "Show"} {quietPlaces.length} with only accepted findings
            </button>
          </p>
        )}
        {view === "container" && showQuiet && (
          <ul className="place-list">
            {quietPlaces.map((g) => (
              <PlaceRow key={g.key} g={g} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {view === "list" && serious.length > 0 && (
          <ul className="finding-list">
            {serious.map((f) => (
              <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {view === "list" && low.length > 0 && (
          <p>
            <button className="link-button" onClick={() => setShowLow((v) => !v)}>
              {showLow ? "Hide" : "Show"} {low.length} low finding{low.length === 1 ? "" : "s"}
            </button>
          </p>
        )}
        {view === "list" && showLow && (
          <ul className="finding-list">
            {low.map((f) => (
              <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={accept} />
            ))}
          </ul>
        )}
        {view === "list" && accepted.length > 0 && (
          <p>
            <button className="link-button" onClick={() => setShowAccepted((v) => !v)}>
              {showAccepted ? "Hide" : "Show"} {accepted.length} accepted
            </button>
          </p>
        )}
        {view === "list" && showAccepted && (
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
export function ReviewByType({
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

  async function acceptAll(ids: string[], opts: AcceptOptions) {
    setBusy(true);
    onError(null);
    try {
      await api.acceptFindings(ids, true, opts);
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
                    <AcceptForm
                      count={g.findings.length}
                      busy={busy}
                      onAccept={(o) => void acceptAll(g.findings.map((f) => f.id), o)}
                      onCancel={() => setConfirming(null)}
                    />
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
          Accepting keeps the findings listed (under “accepted”) and stops them alerting, until you undo it or for the
          time you choose. New findings of the same kind still show up. You can undo each one from the accepted list.
        </p>
      )}
    </div>
  );
}
