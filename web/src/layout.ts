// SPDX-License-Identifier: AGPL-3.0-or-later
// Merges what the agents discovered with the layout saved on the hub.
//
// The saved layout is one ordered list of groups. It reflows: the order
// and grouping stay the same on every screen, only the number of columns
// changes.

import type { Container, Group, Layout, NodeView } from "./types";

export type Item =
  | { kind: "node"; key: string; node: NodeView }
  | { kind: "container"; key: string; node: NodeView; container: Container };

export interface ViewGroup extends Group {
  auto: boolean;
}

export const EMPTY_LAYOUT: Layout = { version: 1, groups: [], hidden: [], overrides: {} };

export function autoGroupId(node: string): string {
  return `auto:${node}`;
}

export function collectItems(nodes: NodeView[]): Map<string, Item> {
  const items = new Map<string, Item>();
  for (const node of nodes) {
    items.set(node.key, { kind: "node", key: node.key, node });
    for (const container of node.containers) {
      items.set(container.key, { kind: "container", key: container.key, node, container });
    }
  }
  return items;
}

/**
 * Returns the groups to show: saved groups in their saved order, with
 * anything newly discovered added to its node's group (created at the end
 * if needed). Items that no longer exist are dropped from the view.
 */
export function mergeLayout(layout: Layout, items: Map<string, Item>): ViewGroup[] {
  const placed = new Set<string>();
  const groups: ViewGroup[] = layout.groups.map((g) => {
    const kept = g.items.filter((k) => items.has(k) && !placed.has(k));
    kept.forEach((k) => placed.add(k));
    return { ...g, items: kept, auto: g.id.startsWith("auto:") };
  });

  for (const [key, item] of items) {
    if (placed.has(key)) continue;
    const gid = autoGroupId(item.node.name);
    let group = groups.find((g) => g.id === gid);
    if (!group) {
      group = { id: gid, title: item.node.name, items: [], auto: true };
      groups.push(group);
    }
    if (item.kind === "node") group.items.unshift(key);
    else group.items.push(key);
    placed.add(key);
  }
  return groups;
}

/** Turns the groups being edited back into a layout to save. */
export function toLayout(groups: Group[], hidden: string[], overrides: Layout["overrides"]): Layout {
  return {
    version: 1,
    groups: groups.map(({ id, title, collapsed, items }) => ({ id, title, collapsed: !!collapsed, items })),
    hidden: [...new Set(hidden)],
    overrides,
  };
}

/** Moves an item to a group and position. Returns new arrays. */
export function moveItem(groups: Group[], key: string, toGroup: string, toIndex: number): Group[] {
  const next = groups.map((g) => ({ ...g, items: g.items.filter((k) => k !== key) }));
  const target = next.find((g) => g.id === toGroup);
  if (!target) return groups;
  const index = Math.max(0, Math.min(toIndex, target.items.length));
  target.items.splice(index, 0, key);
  return next;
}

export function findGroup(groups: Group[], key: string): Group | undefined {
  return groups.find((g) => g.id === key || g.items.includes(key));
}

export type Health = "healthy" | "warning" | "critical" | "stopped" | "offline";

export function containerHealth(c: Container, nodeOnline: boolean): Health {
  if (!nodeOnline) return "offline";
  const status = c.status.toLowerCase();
  if (status.includes("(unhealthy)")) return "critical";
  switch (c.state) {
    case "running":
      return status.includes("(health: starting)") ? "warning" : "healthy";
    case "restarting":
    case "paused":
      return "warning";
    case "dead":
      return "critical";
    default:
      return "stopped";
  }
}

export function displayName(item: Item, layout: Layout): string {
  const override = layout.overrides[item.key]?.title;
  if (override) return override;
  if (item.kind === "node") return item.node.name;
  return item.container.labels["ops.name"] || item.container.service?.name || item.container.name;
}
