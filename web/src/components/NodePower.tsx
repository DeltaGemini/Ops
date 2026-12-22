// SPDX-License-Identifier: AGPL-3.0-or-later
// Shut down, reboot or wake a node from its tile. Shutting down and
// rebooting are confirmed and sent to the node's executor (which refuses
// unless its config turns power control on); waking runs the Wake-on-LAN
// action that names the node. All are recorded with the action runs.
import { useEffect, useState } from "react";
import { runText } from "../actions";
import { api, ApiError } from "../api";
import { useNodeName } from "../nodeNames";
import type { ActionRun, NodeView, PowerAction } from "../types";
import { BellOffIcon, PowerIcon, RestartIcon } from "./Icons";
import { StateChip, type ChipAction } from "./StateChip";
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
  const nodeName = useNodeName();
  useEffect(() => {
    if (!run) return;
    const t = window.setTimeout(onDone, 30_000);
    return () => window.clearTimeout(t);
  }, [run, onDone]);
  if (!run) return null;
  return (
    <p className="widget-note" data-tone={run.status === "done" ? undefined : "critical"} role="status">
      {runText(run, nodeName)}
    </p>
  );
}

/** The state chip on a node tile: online or offline and, for someone who
 * can make changes, reboot and shut down while the node is online with an
 * executor, wake while it is off and a wake action names it. */
const SNOOZE_CHOICES: [number, string][] = [
  [8, "for 8 hours"],
  [24, "for a day"],
  [24 * 7, "for a week"],
];

export function NodePower({
  node,
  title,
  summary,
  controls,
  onSent,
  snoozedUntil = null,
  onSnoozed,
}: {
  node: NodeView;
  title: string;
  summary?: string;
  /** Whether the actions are offered (a writable hub, not editing). */
  controls: boolean;
  onSent: (r: ActionRun) => void;
  /** When this node's alerts resume; null when they aren't snoozed. */
  snoozedUntil?: number | null;
  onSnoozed?: (until: number | null) => void;
}) {
  const nodeName = useNodeName();
  const [asking, setAsking] = useState<PowerAction | null>(null);
  const [waking, setWaking] = useState(false);

  async function snooze(hours: number) {
    try {
      onSnoozed?.((await api.snoozeNode(node.name, hours)).snoozed_until);
    } catch (err) {
      onSent({
        action: null,
        name: hours ? "Snooze alerts" : "Resume alerts",
        at: Date.now() / 1000,
        by: "",
        node: null,
        status: "failed",
        error: err instanceof ApiError ? err.message : "Could not change the snooze.",
      });
    }
  }

  const power = controls && Boolean(node.executor && node.online);
  const wake = controls && !node.online ? node.wake : null;

  async function sendWake() {
    setWaking(true);
    try {
      onSent(await api.powerNode(node.name, "wake"));
    } catch (err) {
      onSent({
        action: wake?.action ?? null,
        name: wake?.name ?? `Wake ${nodeName(node.name)}`,
        at: Date.now() / 1000,
        by: "",
        node: null,
        status: "failed",
        error: err instanceof ApiError ? err.message : `Could not wake ${nodeName(node.name)}.`,
      });
    }
    setWaking(false);
  }

  const actions: ChipAction[] = [];
  if (wake) {
    actions.push({
      key: "wake",
      label: "Wake",
      icon: <PowerIcon />,
      disabled: !wake.available,
      title: wake.why_not ?? `Send a Wake-on-LAN packet (${wake.name})`,
      onSelect: () => void sendWake(),
    });
  }
  if (power) {
    for (const action of ["reboot", "shutdown"] as const) {
      actions.push({
        key: action,
        label: `${VERB[action]}…`,
        icon: action === "reboot" ? <RestartIcon /> : <PowerIcon />,
        onSelect: () => setAsking(action),
      });
    }
  }

  if (controls && onSnoozed) {
    if (snoozedUntil) {
      actions.push({
        key: "unsnooze",
        label: "Resume alerts",
        icon: <BellOffIcon />,
        title: `Send this node's offline and running-hot notifications again`,
        onSelect: () => void snooze(0),
      });
    } else {
      for (const [hours, text] of SNOOZE_CHOICES) {
        actions.push({
          key: `snooze-${hours}`,
          label: `Snooze alerts ${text}`,
          icon: <BellOffIcon />,
          title: "No offline, back or running-hot notifications for this node meanwhile; outages are still recorded",
          onSelect: () => void snooze(hours),
        });
      }
    }
  }

  return (
    <>
      <StateChip
        health={node.online ? "healthy" : "offline"}
        label={node.online ? "Online" : "Offline"}
        summary={summary}
        actions={actions}
        busy={waking ? "Waking" : null}
        menuLabel={actions.length ? `Actions for ${title}` : undefined}
      />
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
  const nodeName = useNodeName();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const verb = VERB[action];

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.powerNode(node.name, action);
      if (r.status === "done") return onSent(r);
      setError(runText(r, nodeName));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : `Could not ${verb.toLowerCase()} ${nodeName(node.name)}.`);
    }
    setBusy(false);
  }

  return (
    <Modal title={`${verb} ${nodeName(node.name)}`} onClose={onClose}>
      <p>
        {verb} <strong>{nodeName(node.name)}</strong>?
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
          An Ops hub runs on {nodeName(node.name)}. Its dashboard is unavailable
          {action === "reboot" ? " until the node is back" : " while the node is off"}; use the other hub meanwhile.
        </p>
      )}
      <p className="muted small">
        Sent to {nodeName(node.name)}'s executor, which runs <code>systemctl {action === "reboot" ? "reboot" : "poweroff"}</code>{" "}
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
