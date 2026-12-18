// SPDX-License-Identifier: AGPL-3.0-or-later
// Wording for update and rollback jobs, kept apart from the UI so it can be tested.
import type { ControlAction, JobItem, JobStep, UpdateItem, UpdateJob, UpdatePolicy } from "./types";

export const POLICY_NAMES: Record<UpdatePolicy, string> = {
  manual: "Manual",
  "auto-patch": "Auto: patch",
  "auto-all": "Auto: all",
};

export const POLICY_HELP: Record<UpdatePolicy, string> = {
  manual: "Ops only lists updates; you choose when to run them.",
  "auto-patch":
    "Updated automatically after each check when its tag names a version (such as 10.11 or 16-alpine) and that tag has a new image.",
  "auto-all": "Updated automatically after each check whenever its tag has a new image, including latest.",
};

const STEP_NAMES: Record<JobStep["command"], string> = {
  pull_image: "Pull",
  redeploy_stack: "Redeploy",
  rollback: "Roll back",
  health: "Health check",
  start_container: "Start",
  stop_container: "Stop",
  restart_container: "Restart",
  stopped: "Stopped check",
  self_update: "Pull and hand over",
};

/** Container actions: what they're called in titles and confirmations. */
export const CONTROL_VERBS: Record<ControlAction, { verb: string; doing: string; done: string }> = {
  start: { verb: "Start", doing: "Starting", done: "Started and running." },
  stop: { verb: "Stop", doing: "Stopping", done: "Stopped." },
  restart: { verb: "Restart", doing: "Restarting", done: "Restarted and running." },
};

export function isControl(kind: UpdateJob["kind"]): kind is ControlAction {
  return kind === "start" || kind === "stop" || kind === "restart";
}

export function stepName(step: JobStep): string {
  return STEP_NAMES[step.command] ?? step.command;
}

/** One line about an item's outcome. */
export function itemText(item: JobItem, kind: UpdateJob["kind"]): string {
  const last = item.steps[item.steps.length - 1];
  const self = item.steps.some((s) => s.command === "self_update");
  if (self) {
    switch (item.status) {
      case "checking":
        return "Pulled. The executor is recreating it; waiting for it to come back on the new image…";
      case "done":
        return "Updated and running on the new image.";
      case "unchanged":
        return item.note ?? "Already had the newest image; left as it was.";
      case "unhealthy":
        return `Not updated: ${last?.error ?? "check the container"}.`;
    }
  }
  switch (item.status) {
    case "checking":
      return "Waiting for it to come back…";
    case "waiting":
      return "Waiting for its turn.";
    case "running":
      return last ? `${stepName(last)} finished; working on the next step…` : "Starting…";
    case "done":
      if (isControl(kind)) return CONTROL_VERBS[kind].done;
      if (kind === "rollback") return "Back on the previous image and running.";
      return item.steps.some((s) => s.no_rollback)
        ? "Updated and running. No rollback copy: Docker no longer had the previous image."
        : "Updated and running.";
    case "unchanged":
      return "Already had the newest image; redeployed and running.";
    case "rolled_back":
      return item.note ?? "Put back on its previous image with the rest of its stack.";
    case "unhealthy":
      if (item.note) return `Redeployed, but not healthy: ${failedStep(item)?.error ?? "check the container"}. ${item.note}`;
      if (isControl(kind)) return `${CONTROL_VERBS[kind].verb === "Start" ? "Started" : "Restarted"}, but not healthy: ${last?.error ?? "check the container"}.`;
      return `Redeployed, but not healthy: ${last?.error ?? "check the container"}.`;
    case "refused":
      return `The executor refused: ${last?.error ?? "no reason given"}.`;
    case "interrupted":
      return "Cut short when the hub restarted; check the container.";
    case "skipped":
      return item.note ?? "Skipped.";
    default: {
      const failed = failedStep(item);
      if (item.note) return failed ? `${stepName(failed)} failed: ${failed.error ?? "no reason given"}. ${item.note}` : item.note;
      return `${last ? stepName(last) : "Update"} failed: ${last?.error ?? "no reason given"}.`;
    }
  }
}

export interface Progress {
  /** 0 to 100. */
  percent: number;
  state: "waiting" | "active" | "done" | "failed" | "skipped";
}

const FAILED: JobItem["status"][] = ["unhealthy", "failed", "refused", "interrupted", "rolled_back"];

/**
 * How far an item has got, from the steps it has finished. An update is
 * pull, redeploy, health check (pull and hand over, then the restart, for
 * Ops's own agent and hub); a rollback or container action is the command,
 * then its check. A running step shows as half done.
 */
export function itemProgress(item: JobItem, kind: UpdateJob["kind"]): Progress {
  if (item.status === "done" || item.status === "unchanged") return { percent: 100, state: "done" };
  if (item.status === "skipped") return { percent: 100, state: "skipped" };
  if (item.status === "waiting") return { percent: 0, state: "waiting" };
  const self = item.steps.some((s) => s.command === "self_update");
  const total = kind === "update" ? (self ? 2 : 3) : 2;
  const done = item.steps.filter((s) => s.status === "done").length;
  if (FAILED.includes(item.status)) {
    return { percent: Math.max(10, Math.round((Math.min(done + 1, total) / total) * 100)), state: "failed" };
  }
  const reached = Math.min(done + 0.5, total - 0.25);
  return { percent: Math.round((reached / total) * 100), state: "active" };
}

/** The whole job: the average of its items, and how many have finished. */
export function jobProgress(job: UpdateJob): { percent: number; finished: number; total: number } {
  const all = job.items.map((i) => itemProgress(i, job.kind));
  const total = all.length;
  const finished = all.filter((p) => p.state !== "active" && p.state !== "waiting").length;
  const percent = total ? Math.round(all.reduce((sum, p) => sum + p.percent, 0) / total) : 0;
  return { percent, finished, total };
}

/** The step that failed, for its error (a rollback may come after it). */
function failedStep(item: JobItem): JobStep | undefined {
  return [...item.steps].reverse().find((s) => s.status !== "done");
}

export function jobTitle(job: UpdateJob): string {
  const n = job.items.length;
  const what = n === 1 ? job.items[0].container : `${n} containers`;
  const title = isControl(job.kind)
    ? `${CONTROL_VERBS[job.kind].verb} ${what}`
    : job.kind === "rollback"
      ? `Roll back ${what}`
      : job.automatic ? `Automatic update: ${what}` : `Update ${what}`;
  return job.takeover ? `${title} (during takeover${job.hub ? `, on ${job.hub}` : ""})` : title;
}

export function jobStatusText(job: UpdateJob): string {
  switch (job.status) {
    case "running":
      return "Running";
    case "done":
      return "Done";
    case "partial":
      return "Needs attention";
    case "interrupted":
      return "Interrupted";
    case "skipped":
      return "Skipped";
    default:
      return "Failed";
  }
}

/** An update whose pull changed the image left a rollback point on the node. */
export function canRollback(job: UpdateJob, item: JobItem): boolean {
  if (job.kind !== "update" || job.status === "running") return false;
  const pull = item.steps.find((s) => s.command === "pull_image" && s.status === "done");
  return !!pull && !pull.no_rollback && !!pull.image_before && !!pull.image_after && pull.image_before !== pull.image_after;
}

/** Shortened image ID for display. */
export function shortId(id: string | null | undefined): string {
  if (!id) return "";
  return id.replace(/^sha256:/, "").slice(0, 12);
}

/** Stacks in a preview whose containers update together, with their members. */
export function stackGroups(ready: { key: string }[], info: UpdateItem[]): { node: string; stack: string; names: string[] }[] {
  const byKey = new Map(info.map((u) => [u.key, u]));
  const groups = new Map<string, { node: string; stack: string; names: string[] }>();
  for (const r of ready) {
    const u = byKey.get(r.key);
    if (!u?.stack || !u.stack_together) continue;
    const id = `${u.node}/${u.stack}`;
    const g = groups.get(id) ?? { node: u.node, stack: u.stack, names: [] };
    g.names.push(u.container);
    groups.set(id, g);
  }
  return [...groups.values()].filter((g) => g.names.length > 1);
}
