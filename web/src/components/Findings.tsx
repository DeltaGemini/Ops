// SPDX-License-Identifier: AGPL-3.0-or-later
/** Security findings on the Alerts page: severity bar, findings grouped by container (or a flat list), CVEs by
 * package, export, and review by type. */
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, saveText } from "../api";
import { ago, day } from "../format";
import {
  countsText,
  findingPlace,
  groupByPlace,
  groupByRule,
  hostReportText,
  matchesContainer,
  placeName,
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
  PackageSummary,
  ScannerStatus,
  SecuritySummary,
  TailscaleStatus,
} from "../types";
import type { PlaceGroup } from "../security";

export const SEVERITY_NAMES: Record<Finding["severity"], string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
};

const ACCEPT_FOR: [number | null, string][] = [
  [null, "until I undo it"],
  [30, "for 30 days"],
  [90, "for 90 days"],
  [365, "for a year"],
];

/** Accept one finding or several: an optional reason, and for how long. */
export function AcceptForm({
  count,
  busy,
  onAccept,
  onCancel,
}: {
  /** How many findings this accepts, when more than one. */
  count?: number;
  busy: boolean;
  onAccept: (o: AcceptOptions) => void;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState("");
  const [days, setDays] = useState<number | null>(null);
  return (
    <form
      className="accept-form small"
      onSubmit={(e) => {
        e.preventDefault();
        onAccept({ reason: reason.trim() || undefined, days });
      }}
    >
      <label>
        <span>
          Reason <span className="muted">(optional)</span>
        </span>
        <input
          type="text"
          maxLength={300}
          value={reason}
          placeholder="Why this is fine here"
          onChange={(e) => setReason(e.target.value)}
          autoFocus
        />
      </label>
      <label>
        Accept
        <select value={days ?? ""} onChange={(e) => setDays(e.target.value ? Number(e.target.value) : null)}>
          {ACCEPT_FOR.map(([d, text]) => (
            <option key={text} value={d ?? ""}>
              {text}
            </option>
          ))}
        </select>
      </label>
      <span className="accept-form-buttons">
        <button className="button primary" type="submit" disabled={busy}>
          {count && count > 1 ? `Accept ${count}` : "Accept"}
        </button>
        <button className="button" type="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </span>
    </form>
  );
}

export function FindingRow({
  f,
  canAccept,
  onAccept,
  inGroup = false,
}: {
  f: Finding;
  canAccept: boolean;
  /** Listed under its container's row, which already says where it is. */
  inGroup?: boolean;
  /** Accept (with options) or, for an accepted finding, undo that. */
  onAccept: (f: Finding, opts?: AcceptOptions) => Promise<void>;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  async function send(opts?: AcceptOptions) {
    setBusy(true);
    try {
      await onAccept(f, opts);
      setAsking(false);
    } finally {
      setBusy(false);
    }
  }
  return (
    <li className="finding" data-severity={f.severity} data-accepted={f.accepted || undefined}>
      <div className="finding-head">
        <span className="severity-badge" data-severity={f.severity}>
          {SEVERITY_NAMES[f.severity]}
        </span>
        <strong>{f.title}</strong>
        <span className="muted small">
          {" "}
          {!inGroup && findingPlace(f)}
          {!inGroup && !f.node_online && " (offline; last known settings)"}
          {f.first_seen ? `${inGroup ? "" : " · "}since ${ago(f.first_seen)}` : ""}
          {f.accepted && f.accepted_at ? ` · accepted ${ago(f.accepted_at)}` : ""}
          {f.accepted && f.accepted_until ? `, until ${day(f.accepted_until)}` : ""}
        </span>
      </div>
      <p className="small">{f.detail}</p>
      {f.accepted && f.accepted_reason && <p className="small accepted-reason">Accepted because: {f.accepted_reason}</p>}
      {f.cves && f.cves.length > 0 && <CveList f={f} />}
      <div className="finding-actions small">
        {f.fix && (
          <a href={f.fix} target="_blank" rel="noreferrer noopener">
            How to fix
          </a>
        )}
        {canAccept && !asking && (
          <button className="link-button" disabled={busy} onClick={() => (f.accepted ? void send() : setAsking(true))}>
            {f.accepted ? "Undo accept" : "Accept…"}
          </button>
        )}
      </div>
      {asking && <AcceptForm busy={busy} onAccept={(o) => void send(o)} onCancel={() => setAsking(false)} />}
    </li>
  );
}

const PACKAGES_SHOWN = 10;

/** Critical and high vulnerabilities per package: what an update has to
 * bring, most affected first. */
export function PackageTable({ packages, partial, listed }: { packages: PackageSummary[]; partial?: boolean; listed: number }) {
  const [all, setAll] = useState(false);
  const shown = all ? packages : packages.slice(0, PACKAGES_SHOWN);
  return (
    <>
      <table className="cve-table">
        <caption className="visually-hidden">Critical and high vulnerabilities by package</caption>
        <thead>
          <tr>
            <th scope="col">Package</th>
            <th scope="col">Installed</th>
            <th scope="col">Critical</th>
            <th scope="col">High</th>
            <th scope="col">Fixed in</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((p) => (
            <tr key={p.name}>
              <th scope="row">{p.name}</th>
              <td className="mono">{p.installed}</td>
              <td>{p.critical || <span className="muted">0</span>}</td>
              <td>{p.high || <span className="muted">0</span>}</td>
              <td className="mono">
                {p.fixed ? (
                  <>
                    {p.fixed}
                    {p.fixable < p.critical + p.high && (
                      <span className="muted"> ({p.fixable} of {p.critical + p.high})</span>
                    )}
                  </>
                ) : (
                  <span className="muted">no fix yet</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {packages.length > PACKAGES_SHOWN && (
        <button className="link-button" onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer packages" : `Show all ${packages.length} packages`}
        </button>
      )}
      {partial && (
        <p className="muted">
          Counted from the {listed} vulnerabilities listed only. A scanner worker 0.42 or later counts all of them.
        </p>
      )}
    </>
  );
}

export function CveList({ f }: { f: Finding }) {
  const [open, setOpen] = useState(false);
  const [each, setEach] = useState(false);
  const cves = f.cves ?? [];
  const packages = f.packages ?? [];
  const more = (f.cve_total ?? cves.length) - cves.length;
  const byPackage = packages.length > 0;
  const showCves = open && (!byPackage || each);
  return (
    <div className="small">
      <button className="link-button" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {open ? "Hide" : "Show"} vulnerabilities
        {byPackage && ` (${packages.length} package${packages.length === 1 ? "" : "s"})`}
      </button>
      {open && byPackage && (
        <>
          <PackageTable packages={packages} partial={f.packages_partial} listed={cves.length} />
          <p>
            <button className="link-button" onClick={() => setEach((v) => !v)} aria-expanded={each}>
              {each ? "Hide each vulnerability" : "Show each vulnerability"}
            </button>
          </p>
        </>
      )}
      {showCves && (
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
      {showCves && more > 0 && (
        <p className="muted">
          and {more} more critical or high (the worst {cves.length} are listed, fixable ones first).
        </p>
      )}
    </div>
  );
}

/** Save the vulnerability report as a text file, or open it in a new tab. */
export function ExportVulns({ onError }: { onError: (message: string) => void }) {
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

export function SeverityBar({ s }: { s: SecuritySummary }) {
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

/** One container (or node) with its findings: a summary line that opens
 * to the finding cards. */
export function PlaceRow({
  g,
  canAccept,
  onAccept,
}: {
  g: PlaceGroup;
  canAccept: boolean;
  onAccept: (f: Finding, opts?: AcceptOptions) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [showAccepted, setShowAccepted] = useState(false);
  const counts = countsText(g.counts);
  const id = `place-${g.key.replace(/[^A-Za-z0-9_-]/g, "-")}`;
  return (
    <li className="place" data-severity={g.open.length ? g.severity : undefined} data-offline={!g.nodeOnline || undefined}>
      <button className="place-head" aria-expanded={open} aria-controls={id} onClick={() => setOpen((v) => !v)}>
        <span className="place-chevron" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
        {g.open.length > 0 && (
          <span className="severity-badge" data-severity={g.severity}>
            {SEVERITY_NAMES[g.severity]}
          </span>
        )}
        <strong>{placeName(g)}</strong>
        <span className="muted">
          {g.container ? `on ${g.node}` : ""}
          {!g.nodeOnline && " (offline; last known settings)"}
        </span>
        <span className="place-counts">
          {counts || "nothing open"}
          {g.accepted.length > 0 && <span className="muted"> · {g.accepted.length} accepted</span>}
        </span>
        {g.kinds.length > 0 && <span className="place-kinds muted small">{g.kinds.join(", ")}</span>}
      </button>
      {open && (
        <div id={id}>
          {g.open.length > 0 && (
            <ul className="finding-list">
              {g.open.map((f) => (
                <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={onAccept} inGroup />
              ))}
            </ul>
          )}
          {g.accepted.length > 0 && g.open.length > 0 && (
            <p className="small">
              <button className="link-button" onClick={() => setShowAccepted((v) => !v)} aria-expanded={showAccepted}>
                {showAccepted ? "Hide" : "Show"} {g.accepted.length} accepted
              </button>
            </p>
          )}
          {(showAccepted || g.open.length === 0) && g.accepted.length > 0 && (
            <ul className="finding-list">
              {g.accepted.map((f) => (
                <FindingRow key={f.id} f={f} canAccept={canAccept} onAccept={onAccept} inGroup />
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

const VIEW_KEY = "ops.findings.view";

function readView(): "container" | "list" {
  try {
    return window.localStorage.getItem(VIEW_KEY) === "list" ? "list" : "container";
  } catch {
    return "container";
  }
}

export function FindingsSection({ data }: { data: Dashboard }) {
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
        {result && portScanText(result.scanner) && <p className="muted small">{portScanText(result.scanner)}</p>}
        {result && <p className="muted small">{hostReportText(result.hosts)}</p>}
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
                      {n}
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
