// SPDX-License-Identifier: AGPL-3.0-or-later
/** Pieces of the security findings list: rows, CVE and package tables, accept form, severity bar, export. */
import { useState } from "react";
import { api, ApiError, saveText } from "../api";
import { ago, day } from "../format";
import { useNodeName } from "../nodeNames";
import { countsText, findingPlace, placeName } from "../security";
import type { AcceptOptions, Finding, PackageSummary, SecuritySummary } from "../types";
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
  const nodeName = useNodeName();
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
          {!inGroup && findingPlace(f, undefined, nodeName)}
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
  const nodeName = useNodeName();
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
        <strong>{placeName(g, nodeName)}</strong>
        <span className="muted">
          {g.container ? `on ${nodeName(g.node)}` : ""}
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
