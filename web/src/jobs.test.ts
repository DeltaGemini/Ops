// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { canRollback, itemProgress, itemText, jobProgress, jobStatusText, jobTitle, shortId, stackGroups } from "./jobs";
import type { JobItem, UpdateItem, UpdateJob } from "./types";

const pull = (before: string, after: string) => ({
  command: "pull_image" as const,
  status: "done" as const,
  image_before: before,
  image_after: after,
  at: 1,
});

function job(items: JobItem[], extra: Partial<UpdateJob> = {}): UpdateJob {
  return { id: "j", kind: "update", created_at: 1, finished_at: 2, status: "done", items, ...extra };
}

const item = (extra: Partial<JobItem> = {}): JobItem => ({
  key: "container:node-a/app",
  node: "node-a",
  container: "app",
  status: "done",
  steps: [pull("sha256:aaa", "sha256:bbb")],
  ...extra,
});

describe("jobs", () => {
  it("names jobs", () => {
    expect(jobTitle(job([item()]))).toBe("Update app");
    expect(jobTitle(job([item(), item()], { kind: "rollback" }))).toBe("Roll back 2 containers");
  });

  it("offers a rollback only when the image changed", () => {
    expect(canRollback(job([item()]), item())).toBe(true);
    const same = item({ steps: [pull("sha256:aaa", "sha256:aaa")] });
    expect(canRollback(job([same]), same)).toBe(false);
    expect(canRollback(job([item()], { status: "running" }), item())).toBe(false);
    expect(canRollback(job([item()], { kind: "rollback" }), item())).toBe(false);
  });

  it("says when no rollback copy could be kept", () => {
    const noCopy = item({ steps: [{ ...pull("sha256:aaa", "sha256:bbb"), no_rollback: true }] });
    expect(canRollback(job([noCopy]), noCopy)).toBe(false);
    expect(itemText(noCopy, "update")).toContain("No rollback copy");
  });

  it("explains failures with the executor's reason", () => {
    const failed = item({
      status: "failed",
      steps: [{ command: "pull_image", status: "failed", error: "registry unreachable", at: 1 }],
    });
    expect(itemText(failed, "update")).toBe("Pull failed: registry unreachable.");
    const sick = item({ status: "unhealthy", steps: [{ command: "health", status: "failed", error: "app is exited", at: 1 }] });
    expect(itemText(sick, "update")).toContain("app is exited");
  });

  it("marks automatic updates and explains skipped ones", () => {
    expect(jobTitle(job([item()], { automatic: true }))).toBe("Automatic update: app");
    const skipped = item({ status: "skipped", steps: [], note: "Skipped: no rollback copy could be kept." });
    expect(itemText(skipped, "update")).toBe("Skipped: no rollback copy could be kept.");
    expect(jobStatusText(job([skipped], { status: "skipped" }))).toBe("Skipped");
    expect(canRollback(job([skipped]), skipped)).toBe(false);
  });

  it("marks jobs run during a takeover", () => {
    expect(jobTitle(job([item()], { takeover: true, hub: "hub-b" }))).toBe("Update app (during takeover, on hub-b)");
  });

  it("shortens image IDs", () => {
    expect(shortId("sha256:0123456789abcdef")).toBe("0123456789ab");
    expect(shortId(null)).toBe("");
  });

  it("measures progress from finished steps", () => {
    const redeploy = { command: "redeploy_stack" as const, status: "done" as const, at: 2 };
    expect(itemProgress(item({ status: "waiting", steps: [] }), "update")).toEqual({ percent: 0, state: "waiting" });
    // Pulling: half of the first of three stages.
    expect(itemProgress(item({ status: "running", steps: [] }), "update")).toEqual({ percent: 17, state: "active" });
    expect(itemProgress(item({ status: "running" }), "update").percent).toBe(50);
    expect(itemProgress(item({ status: "checking", steps: [pull("a", "b"), redeploy] }), "update").percent).toBe(83);
    // Ops's own agent: pull and hand over, then the restart.
    const self = { command: "self_update" as const, status: "done" as const, at: 1 };
    expect(itemProgress(item({ status: "checking", steps: [self] }), "update").percent).toBe(75);
    expect(itemProgress(item(), "update")).toEqual({ percent: 100, state: "done" });
    expect(itemProgress(item({ status: "unchanged" }), "update").state).toBe("done");
    expect(itemProgress(item({ status: "failed", steps: [] }), "update").state).toBe("failed");
    const j = job([item(), item({ status: "waiting", steps: [] }), item({ status: "running" })], { status: "running" });
    expect(jobProgress(j)).toEqual({ percent: 50, finished: 1, total: 3 });
  });

  it("explains stack updates", () => {
    const health = { command: "health" as const, status: "failed" as const, error: "app is exited", at: 3 };
    const back = { command: "rollback" as const, status: "done" as const, at: 4 };
    const bad = item({ status: "unhealthy", steps: [pull("a", "b"), health, back], note: "Stack photos was put back on its previous images." });
    expect(itemText(bad, "update")).toBe("Redeployed, but not healthy: app is exited. Stack photos was put back on its previous images.");
    const mate = item({ status: "rolled_back", note: "Put back on its previous image with the rest of stack photos, because app failed." });
    expect(itemText(mate, "update")).toContain("because app failed");
    expect(itemProgress(mate, "update").state).toBe("failed");
  });
  it("groups a preview by stacks that update together", () => {
    const u = (container: string, stack: string | null, together = true) =>
      ({ key: `container:node-a/${container}`, node: "node-a", container, stack, stack_together: together }) as UpdateItem;
    const info = [u("server", "photos"), u("ml", "photos"), u("solo", "other"), u("x", null), u("p", "sep", false), u("q", "sep", false)];
    const ready = info.map((i) => ({ key: i.key }));
    expect(stackGroups(ready, info)).toEqual([{ node: "node-a", stack: "photos", names: ["server", "ml"] }]);
  });
});
