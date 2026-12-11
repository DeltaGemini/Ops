// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import {
  collectItems,
  containerHealth,
  EMPTY_LAYOUT,
  iconOf,
  LINKS_GROUP,
  matchesSearch,
  mergeLayout,
  moveItem,
  newLinkKey,
  toLayout,
  urlOf,
} from "./layout";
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
