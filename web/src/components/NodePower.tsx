// SPDX-License-Identifier: AGPL-3.0-or-later
// Shut down, reboot or wake a node from its tile. Shutting down and
// rebooting are confirmed and sent to the node's executor (which refuses
// unless its config turns power control on); waking runs the Wake-on-LAN
// action that names the node. All are recorded with the action runs.
import { useEffect, useRef, useState } from "react";
import { runText } from "../actions";
import { api, ApiError } from "../api";
import type { ActionRun, NodeView, PowerAction } from "../types";
import { MenuIcon, PowerIcon, RestartIcon } from "./Icons";
import { Modal } from "./Modal";

const VERB: Record<PowerAction, string> = {
  shutdown: "Shut down",
  reboot: "Reboot",
};

/** Ops's own hub runs on this node, so its dashboard goes away for a while. */
function runsHub(node: NodeView): boolean {
  return node.containers.some((c) => {
    const repo = c.image.split("@")[0];
    return repo.slice(repo.lastIndexOf("/") + 1).split(":")[0] === "ops-hub" && c.state === "running";
  });
}

/** The result of the last shutdown or reboot sent from the tile, for 30 seconds. */
export function PowerNote({ run, onDone }: { run: ActionRun | null; onDone: () => void }) {
  useEffect(() => {
    if (!run) return;
    const t = window.setTimeout(onDone, 30_000);
    return () => window.clearTimeout(t);
  }, [run, onDone]);
  if (!run) return null;
  return (
    <p className="widget-note" data-tone={run.status === "done" ? undefined : "critical"} role="status">
      {runText(run)}
    </p>
  );
}

/** The menu button on a node tile: shut down and reboot while the node is
 * online with an executor, wake while it is off and a wake action names it. */
export function NodePower({ node, title, onSent }: { node: NodeView; title: string; onSent: (r: ActionRun) => void }) {
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState<PowerAction | null>(null);
  const [waking, setWaking] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !anchor.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  const power = Boolean(node.executor && node.online);
  const wake = !node.online ? node.wake : null;
  if (!power && !wake) return null;
  const label = power ? "Shut down or reboot" : "Wake";

  async function sendWake() {
    setWaking(true);
    try {
      onSent(await api.powerNode(node.name, "wake"));
    } catch (err) {
      onSent({
        action: wake?.action ?? null,
        name: wake?.name ?? `Wake ${node.name}`,
        at: Date.now() / 1000,
        by: "",
        node: null,
        status: "failed",
        error: err instanceof ApiError ? err.message : `Could not wake ${node.name}.`,
      });
    }
    setWaking(false);
  }

  return (
    <>
      <div className="menu-anchor tile-control" ref={anchor}>
        <button
          className="icon-button"
          aria-label={`${label} ${title}`}
          title={label}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setOpen((o) => !o);
          }}
        >
          <MenuIcon />
        </button>
        {open && (
          <div className="menu" role="menu">
            {wake && (
              <button
                className="menu-item"
                role="menuitem"
                disabled={!wake.available || waking}
                title={wake.why_not ?? `Send a Wake-on-LAN packet (${wake.name})`}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setOpen(false);
                  void sendWake();
                }}
              >
                <PowerIcon /> {waking ? "Waking…" : "Wake"}
              </button>
            )}
            {power &&
              (["reboot", "shutdown"] as const).map((action) => (
                <button
                  key={action}
                  className="menu-item"
                  role="menuitem"
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setOpen(false);
                    setAsking(action);
                  }}
                >
                  {action === "reboot" ? <RestartIcon /> : <PowerIcon />} {VERB[action]}…
                </button>
              ))}
          </div>
        )}
      </div>
      {asking && (
        <ConfirmPower
          node={node}
          action={asking}
          onClose={() => setAsking(null)}
          onSent={(r) => {
            onSent(r);
            setAsking(null);
          }}
        />
      )}
    </>
  );
}

function ConfirmPower({
  node,
  action,
  onClose,
  onSent,
}: {
  node: NodeView;
  action: PowerAction;
  onClose: () => void;
  onSent: (r: ActionRun) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const verb = VERB[action];

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.powerNode(node.name, action);
      if (r.status === "done") return onSent(r);
      setError(runText(r));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : `Could not ${verb.toLowerCase()} ${node.name}.`);
    }
    setBusy(false);
  }

  return (
    <Modal title={`${verb} ${node.name}`} onClose={onClose}>
      <p>
        {verb} <strong>{node.name}</strong>?
      </p>
      <p className="muted small">
        {action === "reboot"
          ? "Everything on it stops and starts again; containers come back according to their restart policies. It should be back within a few minutes."
          : node.wake
            ? "Everything on it stops. Start it again with Wake in this menu, which appears while it is off."
            : "Everything on it stops. It stays off until it is started with its power button, or with Wake-on-LAN if it supports it."}
      </p>
      {runsHub(node) && (
        <p className="banner" data-tone="warning">
          An Ops hub runs on {node.name}. Its dashboard is unavailable
          {action === "reboot" ? " until the node is back" : " while the node is off"}; use the other hub meanwhile.
        </p>
      )}
      <p className="muted small">
        Sent to {node.name}'s executor, which runs <code>systemctl {action === "reboot" ? "reboot" : "poweroff"}</code>{" "}
        a few seconds after answering. It refuses while an update runs there, and unless its config turns power control
        on.
      </p>
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      <div className="form-actions">
        <button className="button primary" disabled={busy} onClick={confirm} autoFocus>
          {busy ? "Sending…" : verb}
        </button>
        <button className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
