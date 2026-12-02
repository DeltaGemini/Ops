// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { collectItems, containerHealth, EMPTY_LAYOUT, mergeLayout, moveItem, toLayout } from "./layout";
import type { Container, NodeView } from "./types";

function container(node: string, name: string, extra: Partial<Container> = {}): Container {
  return {
    key: `container:${node}/${name}`,
    id: name,
    name,
    image: `example/${name}`,
    state: "running",
    status: "Up 1 hour",
    created: 0,
    ports: [],
    labels: {},
    service: null,
    url: null,
    ...extra,
  };
}

function node(name: string, containers: string[], online = true): NodeView {
  return {
    name,
    key: `node:${name}`,
    online,
    last_seen: 0,
    snapshot_at: 0,
    address: null,
    agent_version: "0.1.0",
    host: null,
    docker: null,
    containers: containers.map((c) => container(name, c)),
  };
}

describe("mergeLayout", () => {
  it("groups everything by node when nothing is saved", () => {
    const items = collectItems([node("node-a", ["b", "a"]), node("node-b", [])]);
    const groups = mergeLayout(EMPTY_LAYOUT, items);
    expect(groups.map((g) => g.id)).toEqual(["auto:node-a", "auto:node-b"]);
    expect(groups[0].items).toEqual(["node:node-a", "container:node-a/b", "container:node-a/a"]);
    expect(groups[1].items).toEqual(["node:node-b"]);
  });

  it("keeps saved order, drops vanished items and appends new ones", () => {
    const items = collectItems([node("node-a", ["a", "b", "new"])]);
    const layout = {
      ...EMPTY_LAYOUT,
      groups: [
        { id: "media", title: "Media", items: ["container:node-a/b", "container:node-a/gone"] },
        { id: "auto:node-a", title: "node-a", items: ["container:node-a/a", "node:node-a"] },
      ],
    };
    const groups = mergeLayout(layout, items);
    expect(groups[0].items).toEqual(["container:node-a/b"]);
    expect(groups[1].items).toEqual(["container:node-a/a", "node:node-a", "container:node-a/new"]);
  });

  it("never shows an item twice", () => {
    const items = collectItems([node("node-a", ["a"])]);
    const layout = {
      ...EMPTY_LAYOUT,
      groups: [
        { id: "x", title: "X", items: ["container:node-a/a"] },
        { id: "y", title: "Y", items: ["container:node-a/a"] },
      ],
    };
    const all = mergeLayout(layout, items).flatMap((g) => g.items);
    expect(all.filter((k) => k === "container:node-a/a")).toHaveLength(1);
  });
});

describe("moveItem", () => {
  const groups = [
    { id: "g1", title: "", items: ["a", "b", "c"] },
    { id: "g2", title: "", items: [] as string[] },
  ];
  it("reorders within a group", () => {
    expect(moveItem(groups, "a", "g1", 2)[0].items).toEqual(["b", "c", "a"]);
  });
  it("moves between groups, including into an empty one", () => {
    const next = moveItem(groups, "b", "g2", 0);
    expect(next[0].items).toEqual(["a", "c"]);
    expect(next[1].items).toEqual(["b"]);
    expect(groups[0].items).toEqual(["a", "b", "c"]); // input untouched
  });
});

describe("containerHealth", () => {
  it("maps state and status", () => {
    expect(containerHealth(container("n", "x"), true)).toBe("healthy");
    expect(containerHealth(container("n", "x", { status: "Up 1 h (unhealthy)" }), true)).toBe("critical");
    expect(containerHealth(container("n", "x", { state: "exited", status: "Exited (0)" }), true)).toBe("stopped");
    expect(containerHealth(container("n", "x", { state: "restarting" }), true)).toBe("warning");
    expect(containerHealth(container("n", "x"), false)).toBe("offline");
  });
});

describe("toLayout", () => {
  it("dedupes hidden items and strips view-only fields", () => {
    const layout = toLayout([{ id: "g", title: "G", items: ["a"] }], ["a", "a"], {});
    expect(layout).toEqual({ version: 1, groups: [{ id: "g", title: "G", collapsed: false, items: ["a"] }], hidden: ["a"], overrides: {} });
  });
});
