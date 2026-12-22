// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import {
  collectItems,
  containerHealth,
  displayName,
  EMPTY_LAYOUT,
  groupTitle,
  iconOf,
  LINKS_GROUP,
  matchesSearch,
  mergeLayout,
  needsAttention,
  moveItem,
  newLinkKey,
  toLayout,
  urlOf,
} from "./layout";
import { nodeNames } from "./nodeNames";
import { findingPlace } from "./security";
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

describe("node names", () => {
  const layout = { ...EMPTY_LAYOUT, overrides: { "node:node-a": { title: "Attic" } } };
  const items = collectItems([node("node-a", ["web"]), node("node-b", [])]);

  it("shows the owner's name, else the id", () => {
    const name = nodeNames(layout);
    expect(name("node-a")).toBe("Attic");
    expect(name("node-b")).toBe("node-b");
    expect(nodeNames(undefined)("node-a")).toBe("node-a");
    expect(displayName(items.get("node:node-a")!, layout)).toBe("Attic");
    expect(findingPlace({ container: "web", node: "node-a" }, undefined, name)).toBe("web on Attic");
  });

  it("titles a node's own section with its name until the owner types a title", () => {
    expect(groupTitle({ id: "auto:node-a", title: "node-a" }, layout)).toBe("Attic");
    expect(groupTitle({ id: "auto:node-a", title: "Media" }, layout)).toBe("Media");
    expect(groupTitle({ id: "g-1", title: "node-a" }, layout)).toBe("node-a");
  });

  it("finds a node by its name and its id", () => {
    const item = items.get("node:node-a")!;
    expect(matchesSearch(item, layout, "attic")).toBe(true);
    expect(matchesSearch(item, layout, "node-a")).toBe(true);
  });
});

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
    expect(layout).toEqual({ version: 1, groups: [{ id: "g", title: "G", collapsed: false, items: ["a"] }], hidden: ["a"], overrides: {}, links: {} });
  });

  it("keeps a section's tiles per row, and leaves out the automatic setting", () => {
    const layout = toLayout(
      [
        { id: "g", title: "G", columns: 3, items: [] },
        { id: "h", title: "H", columns: null, items: [] },
      ],
      [],
      {},
    );
    expect(layout.groups[0].columns).toBe(3);
    expect("columns" in layout.groups[1]).toBe(false);
  });
});

describe("links and icons", () => {
  const links = { "link:r": { title: "Router", url: "http://192.0.2.1/", icon: "mdi-router" } };

  it("puts links nobody has placed into a Links group", () => {
    const items = collectItems([node("node-a", ["a"])], links);
    const groups = mergeLayout({ ...EMPTY_LAYOUT, links }, items);
    expect(groups.find((g) => g.id === LINKS_GROUP)?.items).toEqual(["link:r"]);
    const placed = mergeLayout({ ...EMPTY_LAYOUT, links, groups: [{ id: "g", title: "Mine", items: ["link:r"] }] }, items);
    expect(placed.find((g) => g.id === LINKS_GROUP)).toBeUndefined();
  });

  it("chooses icons and addresses: layout first, then the defaults", () => {
    const n = node("node-a", ["web"]);
    n.icon = "sh-debian";
    n.containers[0].icon = "sonarr";
    n.containers[0].url = "http://192.0.2.10:8989";
    const items = collectItems([n], links);
    const layout = { ...EMPTY_LAYOUT, links, overrides: { "container:node-a/web": { icon: "mdi-television", url: "http://192.0.2.10/" } } };
    expect(iconOf(items.get("node:node-a")!, layout)).toBe("sh-debian");
    expect(iconOf(items.get("container:node-a/web")!, layout)).toBe("mdi-television");
    expect(iconOf(items.get("container:node-a/web")!, EMPTY_LAYOUT)).toBe("sonarr");
    expect(urlOf(items.get("container:node-a/web")!, layout)).toBe("http://192.0.2.10/");
    expect(urlOf(items.get("container:node-a/web")!, EMPTY_LAYOUT)).toBe("http://192.0.2.10:8989");
    expect(urlOf(items.get("node:node-a")!, EMPTY_LAYOUT)).toBeNull();
    expect(urlOf(items.get("link:r")!, layout)).toBe("http://192.0.2.1/");
  });

  it("saves links with the layout and makes fresh keys", () => {
    expect(toLayout([], [], {}, links).links).toEqual(links);
    expect(newLinkKey({ "link:a": links["link:r"] }, 10)).toBe("link:b");
  });
});

describe("matchesSearch", () => {
  const caddy = container("node-b", "web-front-https", {
    service: { id: "caddy", name: "Caddy", category: "network" } as Container["service"],
  });
  const nodeB = { ...node("node-b", []), containers: [caddy] };
  const items = collectItems([node("node-a", ["jellyfin"]), nodeB], {
    "link:nas": { title: "NAS admin", url: "http://192.0.2.5/" },
  });
  const layout = { ...EMPTY_LAYOUT, overrides: { "container:node-a/jellyfin": { title: "Films" } } };
  const find = (q: string) => [...items.values()].filter((i) => matchesSearch(i, layout, q)).map((i) => i.key);

  it("matches everything when the query is empty", () => {
    expect(find("  ")).toHaveLength(items.size);
  });

  it("matches the shown name, ignoring case and accents", () => {
    expect(find("CADDY")).toEqual(["container:node-b/web-front-https"]);
    expect(find("fílms")).toEqual(["container:node-a/jellyfin"]);
    expect(find("nas")).toEqual(["link:nas"]);
  });

  it("also matches a container's own name", () => {
    expect(find("front")).toEqual(["container:node-b/web-front-https"]);
    expect(find("jellyfin")).toEqual(["container:node-a/jellyfin"]);
  });

  it("needs every word to match", () => {
    expect(find("nas admin")).toEqual(["link:nas"]);
    expect(find("nas films")).toEqual([]);
  });

  it("matches node tiles by name, not their containers", () => {
    expect(find("node-a")).toEqual(["node:node-a"]);
  });
});

describe("needsAttention", () => {
  const none = { alerts: [], security: undefined };
  const n = node("node-a", ["app"]);
  const tile = (nv: NodeView) => ({ kind: "node" as const, key: nv.key, node: nv });
  const ctr = (c: Container, nv = n) => ({ kind: "container" as const, key: c.key, node: nv, container: c });

  it("flags offline, hot and filling nodes", () => {
    expect(needsAttention(tile(n), none)).toBe(false);
    expect(needsAttention(tile(node("node-b", [], false)), none)).toBe(true);
    expect(needsAttention(tile(n), { alerts: [{ kind: "hot", severity: "warning", node: "node-a" }] })).toBe(true);
    const full = { ...n, metrics: { disks: [{ mount: "/", percent: 93 }] } } as unknown as NodeView;
    expect(needsAttention(tile(full), none)).toBe(true);
    expect(needsAttention(tile({ ...n, disk_forecast: { "/": 20 } }), none)).toBe(true);
    expect(needsAttention(tile({ ...n, disk_forecast: { "/": 45 } }), none)).toBe(false);
  });

  it("flags unhealthy containers and services that don't answer", () => {
    expect(needsAttention(ctr(container("node-a", "app")), none)).toBe(false);
    expect(needsAttention(ctr(container("node-a", "app", { status: "Up 1 hour (unhealthy)" })), none)).toBe(true);
    expect(needsAttention(ctr(container("node-a", "app", { state: "restarting" })), none)).toBe(true);
    const down = container("node-a", "app", { widget: { status: "down" } as Container["widget"] });
    expect(needsAttention(ctr(down), none)).toBe(true);
    const app = container("node-a", "app");
    const check = { status: 502, ms: 40, error: null, checked_at: 1, down_since: 1 };
    expect(needsAttention(ctr(app), { ...none, services: { [app.key]: { ...check, ok: false } } })).toBe(true);
    expect(needsAttention(ctr(app), { ...none, services: { [app.key]: { ...check, ok: true } } })).toBe(false);
  });

  it("flags the security widget only for alerting findings", () => {
    const sec = { kind: "security" as const, key: "widget:security" as const };
    expect(needsAttention(sec, { security: { alerting: 0 } as never })).toBe(false);
    expect(needsAttention(sec, { security: { alerting: 2 } as never })).toBe(true);
  });
});
