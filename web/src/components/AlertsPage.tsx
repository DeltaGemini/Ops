// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "../api";
import { ago, clock, duration } from "../format";
import { useNodeName, type NodeName } from "../nodeNames";
import type { Alert, Dashboard, NotificationKind, Outage } from "../types";
import { FindingsSection } from "./Findings";

interface Props {
  data: Dashboard;
}

function alertText(a: Alert, name: NodeName): string {
  const node = name(a.node);
  if (a.kind === "offline") return `${node} is offline${a.since ? ` since ${ago(a.since)}` : ""}`;
  if (a.kind === "primary_unreachable")
    return `Primary hub ${a.node} is unreachable${a.since ? `; last check-in ${ago(a.since)}` : ""}${a.error ? ` (${a.error})` : ""}`;
  if (a.kind === "container")
    return a.problem === "restarting"
      ? `${a.container} on ${node} is restarting`
      : `${a.container} on ${node} is unhealthy`;
  if (a.kind === "disk_full")
    return `${a.disk} on ${node} is ${a.severity === "critical" ? "critically" : "nearly"} full: ${Math.round(a.value ?? 0)} %`;
  if (a.kind === "standby_offline") return `Standby hub ${a.node} hasn't checked in since ${ago(a.since ?? null)}`;
  return `${node} is running hot: ${Math.round(a.value ?? 0)} °C of ${Math.round(a.max ?? 0)} °C`;
}

/** Hub outages are recorded as "hub:NAME". */
function outageName(node: string, name: NodeName): string {
  return node.startsWith("hub:") ? `${node.slice(4)} (hub)` : name(node);
}

const NETWORK: Record<string, string> = {
  up: "node's network was up",
  down: "node's own network was down",
  unknown: "node's network state unknown",
};

export function AlertsPage({ data }: Props) {
  const nodeName = useNodeName();
  const [outages, setOutages] = useState<Outage[] | null>(null);
  const [ntfy, setNtfy] = useState<{ configured: boolean; server: string | null } | null>(null);
  const [sends, setSends] = useState(false);
  const [node, setNode] = useState("");
  const [testState, setTestState] = useState<string | null>(null);
  const [kinds, setKinds] = useState<NotificationKind[]>([]);
  const [kindError, setKindError] = useState<string | null>(null);

  useEffect(() => {
    api.outages(30).then(setOutages).catch(() => setOutages([]));
    api
      .alerts()
      .then((a) => {
        setNtfy(a.ntfy);
        setSends(a.sends_alerts);
        setKinds(a.kinds ?? []);
      })
      .catch(() => undefined);
  }, [data.generated_at]);

  const shown = useMemo(() => (outages ?? []).filter((o) => !node || o.node === node), [outages, node]);
  const live = data.alerts ?? [];

  async function toggleKind(id: string, on: boolean) {
    const before = kinds;
    setKinds((ks) => ks.map((k) => (k.id === id ? { ...k, on } : k)));
    setKindError(null);
    try {
      setKinds(await api.setAlertKinds({ [id]: on }));
    } catch (err) {
      setKinds(before);
      setKindError(err instanceof ApiError ? err.message : "Could not save.");
    }
  }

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
          <p className="panel muted">All nodes are online, within their temperature limits, and no container is unhealthy or restarting.</p>
        ) : (
          <ul className="alert-list">
            {live.map((a, i) => (
              <li key={i} className="banner" data-tone={a.severity}>
                {alertText(a, nodeName)}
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
              {kinds.length > 0 && (
                <div className="form">
                  <fieldset className="switches">
                    <legend>Send a notification when</legend>
                    {kinds.map((k) => (
                      <label key={k.id} className="check">
                        <input
                          type="checkbox"
                          checked={k.on}
                          disabled={!data.hub.writable}
                          onChange={(e) => void toggleKind(k.id, e.target.checked)}
                        />
                        {k.label}
                      </label>
                    ))}
                  </fieldset>
                  {!data.hub.writable && <small className="muted">Change these on the hub in control.</small>}
                  {kindError && (
                    <p className="banner" data-tone="critical" role="alert">
                      {kindError}
                    </p>
                  )}
                </div>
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
              <option key={n.name} value={n.name}>
                {nodeName(n.name)}
              </option>
            ))}
            {[...new Set((outages ?? []).map((o) => o.node).filter((n) => n.startsWith("hub:")))].map((n) => (
              <option key={n} value={n}>
                {outageName(n, nodeName)}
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
                    <td>{outageName(o.node, nodeName)}</td>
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
