// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { updateBadge, updateText } from "./components/Tiles";
import { releaseNotes } from "./components/UpdatesTable";
import { collectItems, EMPTY_LAYOUT, mergeLayout, UPDATES_WIDGET, SECURITY_WIDGET, waitingUpdates } from "./layout";
import type { Container, ContainerUpdate, NodeView, UpdateStatus } from "./types";

function upd(status: UpdateStatus, newer: string[] = []): ContainerUpdate {
  return { status, newer, source: null, checked_at: 0, error: null };
}

function container(name: string, update: ContainerUpdate | null): Container {
  return {
    key: `container:node-a/${name}`,
    id: name,
    name,
    image: `example/${name}:1.0`,
    state: "running",
    status: "Up",
    created: 0,
    ports: [],
    labels: {},
    service: null,
    url: null,
    update,
  };
}

const nodeA = {
  name: "node-a",
  key: "node:node-a",
  online: true,
  last_seen: 0,
  containers: [
    container("web", upd("update")),
    container("db", upd("current")),
    container("cache", upd("newer", ["2.0"])),
    container("old", upd("untagged")),
    container("broken", upd("unknown")),
    container("plain", null),
  ],
} as unknown as NodeView;

describe("waitingUpdates", () => {
  it("follows the hub's waiting flag when it sends one", () => {
    const node = { ...nodeA, containers: [container("pinned", { ...upd("update"), waiting: false }), container("ok", { ...upd("update"), waiting: true })] } as unknown as NodeView;
    expect(waitingUpdates([node]).map((w) => w.container.name)).toEqual(["ok"]);
  });
  it("lists containers with a new image or a stale tag, not a newer tag", () => {
    expect(waitingUpdates([nodeA]).map((w) => w.container.name)).toEqual(["web", "old"]);
  });
});

describe("Security widget", () => {
  it("exists only once placed in a group, and is never added by itself", () => {
    expect(collectItems([nodeA]).has(SECURITY_WIDGET)).toBe(false);
    const groups = [{ id: "g1", title: "Overview", items: [SECURITY_WIDGET] }];
    const items = collectItems([nodeA], {}, groups);
    expect(items.get(SECURITY_WIDGET)?.kind).toBe("security");
    expect(mergeLayout({ ...EMPTY_LAYOUT, groups }, items)[0].items[0]).toBe(SECURITY_WIDGET);
    expect(mergeLayout(EMPTY_LAYOUT, collectItems([nodeA])).some((g) => g.items.includes(SECURITY_WIDGET))).toBe(false);
  });
});

describe("Updates widget", () => {
  it("exists only once placed in a group", () => {
    expect(collectItems([nodeA]).has(UPDATES_WIDGET)).toBe(false);
    const groups = [{ id: "g1", title: "Overview", items: [UPDATES_WIDGET] }];
    const items = collectItems([nodeA], {}, groups);
    expect(items.get(UPDATES_WIDGET)?.kind).toBe("updates");
    const view = mergeLayout({ ...EMPTY_LAYOUT, groups }, items);
    expect(view[0].items[0]).toBe(UPDATES_WIDGET);
  });

  it("is not added automatically to a layout without it", () => {
    const view = mergeLayout(EMPTY_LAYOUT, collectItems([nodeA]));
    expect(view.flatMap((g) => g.items)).not.toContain(UPDATES_WIDGET);
  });
});

describe("updateText", () => {
  it("describes each waiting state", () => {
    expect(updateText(upd("update"))).toBe("new image for this tag");
    expect(updateText(upd("update", ["1.2"]))).toBe("new image; 1.2 also out");
    expect(updateText(upd("newer", ["2.0", "1.9"]))).toBe("2.0 available");
    expect(updateText(upd("untagged"))).toBe("pulled, not recreated");
    expect(updateText(upd("current"))).toBeNull();
    expect(updateText(null)).toBeNull();
  });
});

describe("releaseNotes", () => {
  it("points GitHub sources at their releases", () => {
    expect(releaseNotes("https://github.com/example/app")).toBe("https://github.com/example/app/releases");
    expect(releaseNotes("https://github.com/example/app.git")).toBe("https://github.com/example/app/releases");
    expect(releaseNotes("https://example.internal/app")).toBe("https://example.internal/app");
    expect(releaseNotes(null)).toBeNull();
  });
});

describe("major versions", () => {
  it("are described but not counted as waiting", () => {
    const u = { ...upd("major"), major: ["17"] };
    expect(updateText(u)).toBe("17 available");
    expect(updateBadge(u)).toBe("Major");
    expect(updateBadge(upd("update"))).toBe("Update");
    expect(updateBadge({ ...upd("newer"), newer: ["1.3"] })).toBe("New tag");
    expect(updateBadge(upd("current"))).toBeNull();
    const n = { ...nodeA, containers: [container("pg", u)] } as NodeView;
    expect(waitingUpdates([n])).toEqual([]);
  });
});
