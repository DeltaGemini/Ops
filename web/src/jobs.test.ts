// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { canRollback, itemText, jobStatusText, jobTitle, shortId } from "./jobs";
import type { JobItem, UpdateJob } from "./types";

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
});
