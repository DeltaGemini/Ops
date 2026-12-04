// SPDX-License-Identifier: AGPL-3.0-or-later
// Start, stop and restart a container from its tile. Each action is
// confirmed, runs on the node's executor as a job, and shows in History.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "../api";
import { CONTROL_VERBS, itemText } from "../jobs";
import type { Container, ControlAction, NodeView, UpdateJob } from "../types";
import { MenuIcon, PlayIcon, RestartIcon, StopIcon } from "./Icons";
import { Modal } from "./Modal";

const POLL_MS = 2_000;

interface Running {
  action: ControlAction;
  job: UpdateJob;
}

interface ControlApi {
  /** Running or just-finished actions, by container key. */
  running: Record<string, Running>;
  ask: (node: NodeView, container: Container, title: string, action: ControlAction) => void;
}

const ControlContext = createContext<ControlApi | null>(null);

/** Which actions make sense for a container in this state. */
export function actionsFor(c: Container): ControlAction[] {
  if (c.state === "running" || c.state === "restarting") return ["restart", "stop"];
  if (c.state === "paused") return ["stop"];
  return ["start"];
}

/** Ops's own containers: the hub can't be controlled; the agent can't be stopped. */
export function controlBlocked(image: string, action: ControlAction): string | null {
  const repo = image.split("@")[0];
  const name = repo.slice(repo.lastIndexOf("/") + 1).split(":")[0];
  if (name === "ops-hub") return "Ops can't start, stop or restart its own hub; use your deploy backend.";
  if (name === "ops-agent" && action === "stop") return "Ops won't stop its own agent: nothing could start it again.";
  return null;
}

interface Asking {
  node: NodeView;
  container: Container;
  title: string;
  action: ControlAction;
}

export function ControlProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const [running, setRunning] = useState<Record<string, Running>>({});
  const [asking, setAsking] = useState<Asking | null>(null);

  const ask = useCallback((node: NodeView, container: Container, title: string, action: ControlAction) => {
    setAsking({ node, container, title, action });
  }, []);

  const active = Object.values(running).some((r) => r.job.status === "running");
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(() => {
      for (const [key, r] of Object.entries(running)) {
        if (r.job.status !== "running") continue;
        api
          .updateJob(r.job.id)
          .then((job) => setRunning((all) => ({ ...all, [key]: { ...r, job } })))
          .catch(() => undefined);
      }
    }, POLL_MS);
    return () => window.clearInterval(t);
  }, [active, running]);

  // A finished action's note stays on the tile for a while, then goes.
  useEffect(() => {
    const done = Object.entries(running).filter(([, r]) => r.job.status !== "running");
    if (!done.length) return;
    const t = window.setTimeout(() => {
      setRunning((all) => {
        const next = { ...all };
        for (const [key, r] of done) if (next[key]?.job.id === r.job.id) delete next[key];
        return next;
      });
    }, 15_000);
    return () => window.clearTimeout(t);
  }, [running]);

  return (
    <ControlContext.Provider value={enabled ? { running, ask } : null}>
      {children}
      {asking && (
        <ConfirmControl
          asking={asking}
          onClose={() => setAsking(null)}
          onStarted={(job) => {
            setRunning((all) => ({ ...all, [asking.container.key]: { action: asking.action, job } }));
            setAsking(null);
          }}
        />
      )}
    </ControlContext.Provider>
  );
}

const ICONS: Record<ControlAction, typeof PlayIcon> = { start: PlayIcon, stop: StopIcon, restart: RestartIcon };

/** The menu button on a container tile, and the progress of its last action. */
export function ContainerControls({ node, container, title }: { node: NodeView; container: Container; title: string }) {
  const ctl = useContext(ControlContext);
  const [open, setOpen] = useState(false);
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

  if (!ctl || !node.executor || !node.online) return null;
  const busy = ctl.running[container.key]?.job.status === "running";
  return (
    <div className="menu-anchor tile-control" ref={anchor}>
      <button
        className="icon-button"
        aria-label={`Start, stop or restart ${title}`}
        title="Start, stop or restart"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={busy}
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
          {actionsFor(container).map((action) => {
            const Icon = ICONS[action];
            const blocked = controlBlocked(container.image, action);
            return (
              <button
                key={action}
                className="menu-item"
                role="menuitem"
                disabled={!!blocked}
                title={blocked ?? undefined}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setOpen(false);
                  ctl.ask(node, container, title, action);
                }}
              >
                <Icon /> {CONTROL_VERBS[action].verb}…
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** A line on the tile while an action runs, and for a moment after. */
export function ControlNote({ container }: { container: Container }) {
  const ctl = useContext(ControlContext);
  const r = ctl?.running[container.key];
  if (!r) return null;
  const item = r.job.items[0];
  if (r.job.status === "running") {
    return (
      <p className="widget-note" role="status">
        {CONTROL_VERBS[r.action].doing}…
      </p>
    );
  }
  const ok = r.job.status === "done";
  return (
    <p className="widget-note" data-tone={ok ? undefined : "critical"} role="status">
      {item ? itemText(item, r.job.kind) : ok ? "Done." : "Failed."}
    </p>
  );
}

const EXPLAIN: Record<ControlAction, string> = {
  start: "Start the container as it is. Nothing is pulled or recreated.",
  stop: "Stop the container. It stays stopped until you start it again (here or in your deploy backend), even after the node restarts, unless its restart policy is always.",
  restart: "Stop the container and start it again as it is. Nothing is pulled or recreated.",
};

function ConfirmControl({
  asking,
  onClose,
  onStarted,
}: {
  asking: Asking;
  onClose: () => void;
  onStarted: (job: UpdateJob) => void;
}) {
  const { node, container, title, action } = asking;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const verb = CONTROL_VERBS[action].verb;

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onStarted(await api.controlContainer(container.key, action));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : `Could not ${action} ${title}.`);
      setBusy(false);
    }
  }

  return (
    <Modal title={`${verb} ${title}`} onClose={onClose}>
      <p>
        {verb} <strong>{container.name}</strong> on {node.name}?
      </p>
      <p className="muted small">{EXPLAIN[action]}</p>
      <p className="muted small">
        Runs on {node.name}'s executor as <code>docker container {action} {container.name}</code> and appears in History.
      </p>
      {error && (
        <p className="banner" data-tone="warning" role="status">
          {error}
        </p>
      )}
      <div className="form-actions">
        <button className="button primary" disabled={busy} onClick={confirm} autoFocus>
          {busy ? `${CONTROL_VERBS[action].doing}…` : verb}
        </button>
        <button className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
