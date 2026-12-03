// SPDX-License-Identifier: AGPL-3.0-or-later
// Wording for update and rollback jobs, kept apart from the UI so it can be tested.
import type { JobItem, JobStep, UpdateJob } from "./types";

const STEP_NAMES: Record<JobStep["command"], string> = {
  pull_image: "Pull",
  redeploy_stack: "Redeploy",
  rollback: "Roll back",
  health: "Health check",
};

export function stepName(step: JobStep): string {
  return STEP_NAMES[step.command] ?? step.command;
}

/** One line about an item's outcome. */
export function itemText(item: JobItem, kind: UpdateJob["kind"]): string {
  const last = item.steps[item.steps.length - 1];
  switch (item.status) {
    case "waiting":
      return "Waiting for its turn.";
    case "running":
      return last ? `${stepName(last)} finished; working on the next step…` : "Starting…";
    case "done":
      if (kind === "rollback") return "Back on the previous image and running.";
      return item.steps.some((s) => s.no_rollback)
        ? "Updated and running. No rollback copy: Docker no longer had the previous image."
        : "Updated and running.";
    case "unchanged":
      return "Already had the newest image; redeployed and running.";
    case "unhealthy":
      return `Redeployed, but not healthy: ${last?.error ?? "check the container"}.`;
    case "refused":
      return `The executor refused: ${last?.error ?? "no reason given"}.`;
    case "interrupted":
      return "Cut short when the hub restarted; check the container.";
    default:
      return `${last ? stepName(last) : "Update"} failed: ${last?.error ?? "no reason given"}.`;
  }
}

export function jobTitle(job: UpdateJob): string {
  const n = job.items.length;
  const what = n === 1 ? job.items[0].container : `${n} containers`;
  return job.kind === "rollback" ? `Roll back ${what}` : `Update ${what}`;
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
