// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { actionsFor, controlBlocked } from "./components/ContainerControls";
import { moveSection } from "./components/dashboardDrag";
import { filterJobs } from "./components/History";
import { isControl, itemText, jobTitle } from "./jobs";
import type { Container, Group, UpdateJob } from "./types";

const c = (state: string) => ({ state }) as Container;

function job(kind: UpdateJob["kind"], status: UpdateJob["status"] = "done"): UpdateJob {
  return {
    id: kind + status,
    kind,
    created_at: 1,
    finished_at: 2,
    status,
    items: [{ key: "container:node-a/app", node: "node-a", container: "app", status: "done", steps: [] }],
  };
}

describe("container controls", () => {
  it("offers what makes sense for the state", () => {
    expect(actionsFor(c("running"))).toEqual(["restart", "stop"]);
    expect(actionsFor(c("exited"))).toEqual(["start"]);
    expect(actionsFor(c("created"))).toEqual(["start"]);
    expect(actionsFor(c("paused"))).toEqual(["stop"]);
  });

  it("spares Ops's own hub and agent", () => {
    expect(controlBlocked("ghcr.io/example/ops-hub:0.11", "restart")).toMatch(/own hub/);
    expect(controlBlocked("ghcr.io/example/ops-agent:0.11", "stop")).toMatch(/agent/);
    expect(controlBlocked("ghcr.io/example/ops-agent:0.11", "restart")).toBeNull();
    expect(controlBlocked("example/app:1", "stop")).toBeNull();
  });

  it("words jobs and their outcome", () => {
    expect(isControl("restart")).toBe(true);
    expect(isControl("update")).toBe(false);
    expect(jobTitle(job("restart"))).toBe("Restart app");
    expect(jobTitle(job("stop"))).toBe("Stop app");
    const j = job("start");
    expect(itemText(j.items[0], "start")).toBe("Started and running.");
  });
});

describe("history filter", () => {
  const jobs = [job("update"), job("restart"), job("rollback", "failed"), job("stop", "running")];
  it("splits updates from container actions", () => {
    expect(filterJobs(jobs, "updates").map((j) => j.kind)).toEqual(["update", "rollback"]);
    expect(filterJobs(jobs, "containers").map((j) => j.kind)).toEqual(["restart", "stop"]);
    expect(filterJobs(jobs, "attention").map((j) => j.kind)).toEqual(["rollback"]);
    expect(filterJobs(jobs, "all")).toHaveLength(4);
  });
});

describe("moving sections", () => {
  const g = (id: string): Group => ({ id, title: id, items: [] });
  it("moves a section to another's place", () => {
    const groups = [g("a"), g("b"), g("c")];
    expect(moveSection(groups, "c", "a").map((x) => x.id)).toEqual(["c", "a", "b"]);
    expect(moveSection(groups, "a", "b").map((x) => x.id)).toEqual(["b", "a", "c"]);
    expect(moveSection(groups, "a", "nope")).toBe(groups);
  });
});
