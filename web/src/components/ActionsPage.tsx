// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useState } from "react";
import { actionStatus, actionSummary, normaliseMac, runText } from "../actions";
import { api, ApiError } from "../api";
import { useLoad, usePoll } from "../polling";
import { ago } from "../format";
import { useNodeName } from "../nodeNames";
import type { ActionKind, ActionsResponse, Dashboard, OpsAction } from "../types";
import { BackupsPanel } from "./BackupsPanel";
import { DevicesPanel } from "./DevicesPanel";
import { PowerIcon, RestartIcon } from "./Icons";
import { Modal } from "./Modal";

interface Props {
  data: Dashboard;
}

const POLL_MS = 10_000;

export function ActionsPage({ data }: Props) {
  const nodeName = useNodeName();
  const [res, setRes] = useState<ActionsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<{
    tone: "ok" | "critical";
    text: string;
  } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<OpsAction | "new" | null>(null);

  const load = useCallback(async () => {
    try {
      setRes(await api.actions());
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load actions.");
    }
  }, []);

  useLoad(load);
  usePoll(load, POLL_MS);

  async function run(a: OpsAction) {
    setBusy(a.id);
    setMessage(null);
    try {
      const r = await api.runAction(a.id);
      setMessage({
        tone: r.status === "done" ? "ok" : "critical",
        text: runText(r, nodeName),
      });
    } catch (err) {
      setMessage({
        tone: "critical",
        text: err instanceof ApiError ? err.message : "The action didn't run.",
      });
    } finally {
      setBusy(null);
      load();
    }
  }

  const writable = res?.writable ?? false;
  const nodes = data.nodes.map((n) => n.name);

  return (
    <main className="page actions-page">
      <div className="group-head">
        <h1 className="group-title" tabIndex={-1}>
          Actions
        </h1>
        {writable && (
          <button className="button" onClick={() => setEditing("new")}>
            Add action
          </button>
        )}
      </div>
      {!writable && res && (
        <div className="banner" data-tone="warning">
          This hub isn't in control, so it can't run actions. Use the hub in control.
        </div>
      )}
      {error && (
        <div className="banner" data-tone="critical" role="alert">
          {error}
        </div>
      )}
      {message && (
        <div className="banner" data-tone={message.tone === "ok" ? "healthy" : "critical"} role="status">
          {message.text}
        </div>
      )}
      {res && res.actions.length === 0 && (
        <p className="panel muted">
          No actions yet. A Wake-on-LAN action starts a machine on your network: a node's executor sends the wake-up
          packet, because the hub's container can't reach the network's broadcast address. Shut down and reboot actions
          go to a node's own executor, which refuses them unless its config turns power control on.
        </p>
      )}
      <div className="actions-grid">
        {res?.actions.map((a) => (
          <section key={a.id} className="panel action-card" data-available={a.available}>
            <div className="action-head">
              {a.kind === "reboot" ? <RestartIcon /> : <PowerIcon />}
              <h2>{a.name}</h2>
            </div>
            <p className="muted small">{actionStatus(a, undefined, nodeName)}</p>
            <p className="muted small">{actionSummary(a, nodeName)}</p>
            <div className="form-actions">
              <button className="button primary" disabled={!a.available || busy !== null} onClick={() => run(a)}>
                {busy === a.id ? "Sending…" : "Run"}
              </button>
              {writable && (
                <button className="button" onClick={() => setEditing(a)}>
                  Edit
                </button>
              )}
            </div>
          </section>
        ))}
      </div>
      {res && res.runs.length > 0 && (
        <section className="panel">
          <h2>Recent runs</h2>
          <ul className="action-runs">
            {res.runs.map((r) => (
              <li key={`${r.action}-${r.at}`} data-status={r.status}>
                <span>{ago(r.at)}</span> {r.name}:{" "}
                {r.status !== "done" ? r.error : r.kind && r.kind !== "wake" ? (r.note ?? "sent") : `sent by ${r.node ? nodeName(r.node) : "a node"}`}{" "}
                ({r.by})
              </li>
            ))}
          </ul>
        </section>
      )}
      {res && <DevicesPanel writable={writable} />}
      {res && <BackupsPanel />}
      {editing && (
        <ActionDialog
          action={editing === "new" ? null : editing}
          nodes={nodes}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            load();
          }}
        />
      )}
    </main>
  );
}

function ActionDialog({
  action,
  nodes,
  onClose,
  onSaved,
}: {
  action: OpsAction | null;
  nodes: string[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const nodeName = useNodeName();
  const [kind, setKind] = useState<ActionKind>(action?.kind ?? "wake");
  const [node, setNode] = useState((action?.kind !== "wake" && action?.node) || nodes[0] || "");
  const [wakes, setWakes] = useState((action?.kind === "wake" && action.node) || "");
  const [name, setName] = useState(action?.name ?? "");
  const [mac, setMac] = useState(action?.mac ?? "");
  const [broadcast, setBroadcast] = useState(action?.broadcast ?? "255.255.255.255");
  const [senders, setSenders] = useState<string[]>(action?.senders ?? []);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function toggle(n: string) {
    setSenders((s) => (s.includes(n) ? s.filter((x) => x !== n) : [...s, n]));
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    let body;
    if (kind === "wake") {
      const m = normaliseMac(mac);
      if (!m) return setError("The MAC address should look like aa:bb:cc:dd:ee:ff.");
      if (senders.length === 0) return setError("Choose at least one node to send it.");
      body = {
        id: action?.id,
        name: name.trim(),
        kind,
        mac: m,
        broadcast: broadcast.trim(),
        senders,
        node: wakes || undefined,
      };
    } else {
      if (!node) return setError("Choose the node.");
      body = { id: action?.id, name: name.trim(), kind, node };
    }
    setBusy(true);
    try {
      await api.saveAction(body);
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't save.");
      setBusy(false);
    }
  }

  async function remove() {
    if (!action) return;
    setBusy(true);
    try {
      await api.deleteAction(action.id);
      onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't delete.");
      setBusy(false);
    }
  }

  return (
    <Modal title={action ? `Edit ${action.name}` : "Add action"} onClose={onClose}>
      <form className="form" onSubmit={save} autoComplete="off">
        <label>
          Kind
          <select value={kind} onChange={(e) => setKind(e.target.value as ActionKind)}>
            <option value="wake">Wake-on-LAN</option>
            <option value="reboot">Reboot a node</option>
            <option value="shutdown">Shut down a node</option>
          </select>
        </label>
        <label>
          Name
          <input
            required
            maxLength={60}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={
              kind === "wake" ? "Wake desktop" : `${kind === "reboot" ? "Reboot" : "Shut down"} ${node ? nodeName(node) : "node-a"}`
            }
          />
        </label>
        {kind !== "wake" ? (
          <label>
            Node
            <select value={node} onChange={(e) => setNode(e.target.value)}>
              {nodes.map((n) => (
                <option key={n} value={n}>
                  {nodeName(n)}
                </option>
              ))}
            </select>
            <small>
              Sent to that node's executor, which refuses it unless its config sets <code>"power_control": true</code>.
              Device tokens with the actions scope can run it too.
            </small>
          </label>
        ) : (
          <>
            <label>
              Node it wakes
              <select value={wakes} onChange={(e) => setWakes(e.target.value)}>
                <option value="">Not a node (another machine)</option>
                {nodes.map((n) => (
                  <option key={n} value={n}>
                    {nodeName(n)}
                  </option>
                ))}
              </select>
              <small>When it wakes a node, that node's tile offers Wake in its menu while the node is off.</small>
            </label>
            <label>
              MAC address of the machine to wake
              <input
                required
                spellCheck={false}
                value={mac}
                onChange={(e) => setMac(e.target.value)}
                placeholder="aa:bb:cc:dd:ee:ff"
              />
              <small>
                On Linux: ip link. The machine needs Wake-on-LAN switched on in its firmware and network settings.
              </small>
            </label>
            <label>
              Broadcast address
              <input required spellCheck={false} value={broadcast} onChange={(e) => setBroadcast(e.target.value)} />
              <small>
                255.255.255.255 works on most networks; or your network's broadcast address, such as 192.0.2.255.
              </small>
            </label>
            <fieldset>
              <legend>Sent by (in this order; the first node whose executor is online sends it)</legend>
              {nodes.map((n) => (
                <label key={n} className="check">
                  <input type="checkbox" checked={senders.includes(n)} onChange={() => toggle(n)} />
                  {nodeName(n)}
                  {senders.includes(n) && <small> ({senders.indexOf(n) + 1})</small>}
                </label>
              ))}
            </fieldset>
          </>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <button type="submit" className="button primary" disabled={busy}>
            Save
          </button>
          {action && (
            <button type="button" className="button" disabled={busy} onClick={remove}>
              Delete
            </button>
          )}
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}
