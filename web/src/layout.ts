// SPDX-License-Identifier: AGPL-3.0-or-later
// Merges what the agents discovered with the layout saved on the hub.
//
// The saved layout is one ordered list of groups. It reflows: the order
// and grouping stay the same on every screen, only the number of columns
// changes.

import { nodeNames } from "./nodeNames";
import type { Container, Dashboard, Group, Layout, Link, NodeView } from "./types";

export type Item =
  | { kind: "node"; key: string; node: NodeView }
  | { kind: "container"; key: string; node: NodeView; container: Container }
  | { kind: "link"; key: string; link: Link }
  | { kind: "updates"; key: typeof UPDATES_WIDGET }
  | { kind: "security"; key: typeof SECURITY_WIDGET };

/** Built-in widgets are placed by the owner; they exist while in a group. */
export const UPDATES_WIDGET = "widget:updates";
export const SECURITY_WIDGET = "widget:security";

/** The built-in widgets (Updates, Security): placed only where the owner puts them. */
export function isBuiltIn(item: Item): item is Extract<Item, { kind: "updates" | "security" }> {
  return item.kind === "updates" || item.kind === "security";
}

export interface ViewGroup extends Group {
  auto: boolean;
}

export const EMPTY_LAYOUT: Layout = { version: 1, groups: [], hidden: [], overrides: {}, links: {} };

export const LINKS_GROUP = "auto:links";

export function autoGroupId(node: string): string {
  return `auto:${node}`;
}

export function collectItems(nodes: NodeView[], links: Layout["links"] = {}, groups: Group[] = []): Map<string, Item> {
  const items = new Map<string, Item>();
  if (groups.some((g) => g.items.includes(UPDATES_WIDGET))) {
    items.set(UPDATES_WIDGET, { kind: "updates", key: UPDATES_WIDGET });
  }
  if (groups.some((g) => g.items.includes(SECURITY_WIDGET))) {
    items.set(SECURITY_WIDGET, { kind: "security", key: SECURITY_WIDGET });
  }
  for (const [key, link] of Object.entries(links ?? {})) {
    items.set(key, { kind: "link", key, link });
  }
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
    if (isBuiltIn(item)) continue; // only where the owner put it
    const gid = item.kind === "link" ? LINKS_GROUP : autoGroupId(item.node.name);
    let group = groups.find((g) => g.id === gid);
    if (!group) {
      group = { id: gid, title: item.kind === "link" ? "Links" : item.node.name, items: [], auto: true };
      groups.push(group);
    }
    if (item.kind === "node") group.items.unshift(key);
    else group.items.push(key);
    placed.add(key);
  }
  return groups;
}

/** Turns the groups being edited back into a layout to save. */
export function toLayout(
  groups: Group[],
  hidden: string[],
  overrides: Layout["overrides"],
  links: Layout["links"] = {},
): Layout {
  return {
    version: 1,
    groups: groups.map(({ id, title, collapsed, columns, items }) => ({
      id,
      title,
      collapsed: !!collapsed,
      ...(columns ? { columns } : {}),
      items,
    })),
    hidden: [...new Set(hidden)],
    overrides,
    links: links ?? {},
  };
}

/** A new link key that isn't taken yet. */
export function newLinkKey(links: Layout["links"], now = Date.now()): string {
  let n = now;
  while (`link:${n.toString(36)}` in (links ?? {})) n += 1;
  return `link:${n.toString(36)}`;
}

/** The icon a tile shows: the one chosen in the layout, else the default. */
export function iconOf(item: Item, layout: Layout): string | null {
  const chosen = layout.overrides[item.key]?.icon;
  if (chosen) return chosen;
  if (item.kind === "link") return item.link.icon ?? null;
  if (isBuiltIn(item)) return null;
  if (item.kind === "container") return item.container.icon ?? null;
  return item.node.icon ?? null;
}

/** The address a tile opens when clicked. */
export function urlOf(item: Item, layout: Layout): string | null {
  if (item.kind === "link") return item.link.url;
  if (isBuiltIn(item)) return null;
  const chosen = layout.overrides[item.key]?.url;
  if (chosen) return chosen;
  return item.kind === "container" ? item.container.url : null;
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

/** The worst state in a section, for the dot on its section button: only
 * problems count. Offline nodes are a normal state and stopped containers a
 * choice, so neither marks a section. */
export function sectionHealth(items: (Item | undefined)[]): "critical" | "warning" | null {
  let worst: "critical" | "warning" | null = null;
  for (const item of items) {
    if (item?.kind !== "container") continue;
    const h = containerHealth(item.container, item.node.online);
    if (h === "critical") return "critical";
    if (h === "warning") worst = "warning";
  }
  return worst;
}

export function displayName(item: Item, layout: Layout): string {
  if (item.kind === "link") return item.link.title;
  if (item.kind === "updates") return layout.overrides[item.key]?.title || "Updates";
  if (item.kind === "security") return layout.overrides[item.key]?.title || "Security";
  const override = layout.overrides[item.key]?.title;
  if (override) return override;
  if (item.kind === "node") return nodeNames(layout)(item.node.name);
  return item.container.labels["ops.name"] || item.container.service?.name || item.container.name;
}

const fold = (s: string) =>
  s
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();

/** The title of a section. One Ops made for a node carries the node's id
 * until the owner types another title, so it shows the node's name. */
export function groupTitle(group: Pick<Group, "id" | "title">, layout: Pick<Layout, "overrides">): string {
  return group.id === autoGroupId(group.title) ? nodeNames(layout)(group.title) : group.title;
}

/** The names a tile can be found by: the name it shows and, for a
 * container or node, the name it has on its machine or in Ops itself. */
export function searchNames(item: Item, layout: Layout): string[] {
  const names = [displayName(item, layout)];
  if (item.kind === "node") names.push(item.node.name);
  if (item.kind === "container") names.push(item.container.name);
  return names;
}

/** True when every word of the query appears in one of the tile's names.
 * An empty query matches everything. */
export function matchesSearch(item: Item, layout: Layout, query: string): boolean {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const hay = searchNames(item, layout).map(fold).join(" ");
  return words.every((w) => hay.includes(w));
}

// A newer tag or major version is changed in the deploy backend, so it is not
// counted as waiting.
const WAITING_STATUSES = new Set(["update", "untagged"]);

/** Whether an update counts as waiting: the hub decides (it also knows
 * which containers Ops can't update at all); older hubs only send the
 * status. */
export function isWaiting(u: Container["update"]): boolean {
  if (!u) return false;
  return u.waiting ?? WAITING_STATUSES.has(u.status);
}

/** Containers with an update Ops can apply, for the Updates widget. */
export function waitingUpdates(nodes: NodeView[]): { node: NodeView; container: Container }[] {
  return nodes.flatMap((node) =>
    node.containers.filter((c) => isWaiting(c.update)).map((container) => ({ node, container })),
  );
}

/** A disk this full, or this many days from full, needs attention. */
export const DISK_FULL_PERCENT = 90;
export const DISK_FULL_SOON_DAYS = 30;

/** Whether a tile shows something to deal with, for "Problems only": an
 * offline or hot node, a nearly full disk, an unhealthy container or one
 * whose service doesn't answer, and open critical or high findings. */
export function needsAttention(item: Item, data: Pick<Dashboard, "alerts" | "security" | "services">): boolean {
  switch (item.kind) {
    case "node": {
      const n = item.node;
      if (!n.online) return true;
      if ((data.alerts ?? []).some((a) => a.kind === "hot" && a.node === n.name)) return true;
      if ((n.metrics?.disks ?? []).some((d) => d.percent >= DISK_FULL_PERCENT)) return true;
      return Object.values(n.disk_forecast ?? {}).some((days) => days <= DISK_FULL_SOON_DAYS);
    }
    case "container": {
      const h = containerHealth(item.container, item.node.online);
      if (h === "critical" || h === "warning") return true;
      if (data.services?.[item.key]?.ok === false) return true;
      const w = item.container.widget?.status;
      return w === "down" || w === "error";
    }
    case "security":
      return (data.security?.alerting ?? 0) > 0;
    default:
      return false;
  }
}
