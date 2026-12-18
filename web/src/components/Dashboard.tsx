// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  closestCorners,
  pointerWithin,
  type CollisionDetection,
  DndContext,
  DragOverlay,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragOverEvent,
  type DragStartEvent,
} from "@dnd-kit/core";
import {
  arrayMove,
  rectSortingStrategy,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { api, ApiError } from "../api";
import { ago } from "../format";
import { ControlProvider } from "./ContainerControls";
import {
  collectItems,
  displayName,
  findGroup,
  iconOf,
  LINKS_GROUP,
  matchesSearch,
  mergeLayout,
  needsAttention,
  moveItem,
  newLinkKey,
  toLayout,
  UPDATES_WIDGET,
  SECURITY_WIDGET,
  isBuiltIn,
  waitingUpdates,
  sectionHealth,
} from "../layout";
import type { Dashboard as DashboardData, Group, Layout, Link, Size } from "../types";
import { IconCdn } from "./AppIcon";
import { ChartIcon, EditIcon, FilterIcon, PlusIcon } from "./Icons";
import { DropMenu } from "./DropMenu";
import { HEADER_TOOLS_ID } from "./Header";
import { SecurityData, Tile, UpdatesData } from "./Tiles";
import { WidgetDialog } from "./WidgetDialog";
import { useNarrow } from "../narrow";
import { TileEditor, SectionNav, GroupSection, SortableTile, HubBanners } from "./DashboardParts";
import { isSection, SECTION, sectionId, sizeOf, type Draft, type Editing } from "./dashboardState";

const DETAILS_KEY = "ops.phone-details";
const PROBLEMS_KEY = "ops.problems-only";

/** An on/off choice remembered per browser. */
function useStoredFlag(key: string): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return window.localStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  return [
    on,
    (next: boolean) => {
      setOn(next);
      try {
        window.localStorage.setItem(key, next ? "1" : "0");
      } catch {
        /* private mode: just for this visit */
      }
    },
  ];
}

/** On a phone, container tiles show only their name, state and updates
 * unless the owner asks for details; remembered per browser. */
function usePhoneDetails(): [boolean, (on: boolean) => void] {
  return useStoredFlag(DETAILS_KEY);
}

const NEXT_SIZE: Record<Size, Size> = { s: "m", m: "l", l: "s", strip: "s" };

/** Node tiles also have the compact strip: s, m, l, strip, then s again. */
const NEXT_NODE_SIZE: Record<Size, Size> = { s: "m", m: "l", l: "strip", strip: "s" };

/** A dragged section only lands on sections; a dragged tile only on tiles
 * and groups. A tile goes where the pointer is (a tile under it before the
 * group around it), so a small target such as an empty group can be hit;
 * off every target, the nearest one counts. */
export const collide: CollisionDetection = (args) => {
  const scoped = {
    ...args,
    droppableContainers: args.droppableContainers.filter((c) => isSection(c.id) === isSection(args.active.id)),
  };
  if (!isSection(args.active.id)) {
    const under = pointerWithin(scoped);
    if (under.length) {
      const tile = under.find((c) => scoped.droppableContainers.find((d) => d.id === c.id)?.data.current?.sortable);
      return [tile ?? under[0]];
    }
  }
  return closestCorners(scoped);
};

/** Moves a section to where another one is. Returns a new array. */
export function moveSection(groups: Group[], from: string, to: string): Group[] {
  const a = groups.findIndex((g) => g.id === from);
  const b = groups.findIndex((g) => g.id === to);
  if (a < 0 || b < 0 || a === b) return groups;
  return arrayMove(groups, a, b);
}

/** After a tile moves to another section while dragging, the next move to
 * a section waits this long, so the sections' new sizes settle first. */
const SECTION_MOVE_PAUSE_MS = 250;

/** Section colours repeat after this many sections. */
const SECTION_COLOURS = 8;

interface Props {
  data: DashboardData;
  onSaved: (layout: Layout) => void;
  onRefresh: () => void;
  /** The header's search box filters the tiles by name. */
  query: string;
  onQuery: (q: string) => void;
}

export function Dashboard({ data, onSaved, onRefresh, query, onQuery }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const narrow = useNarrow();
  const [details, setDetails] = usePhoneDetails();
  // "Problems only": just the tiles that need attention; remembered per browser.
  const [problemsOnly, setProblemsOnly] = useStoredFlag(PROBLEMS_KEY);
  const links = draft ? draft.links : data.layout.links;
  const placed = draft ? draft.groups : data.layout.groups;
  const items = useMemo(() => collectItems(data.nodes, links, placed), [data.nodes, links, placed]);
  const waiting = useMemo(() => waitingUpdates(data.nodes), [data.nodes]);
  const groups = useMemo(() => mergeLayout(data.layout, items), [data.layout, items]);
  const [tileEdit, setTileEdit] = useState<Editing>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState<string | null>(null);

  const [collapsed, setCollapsed] = useState<Set<string>>(loadCollapsed);
  const toggleCollapsed = (id: string, open?: boolean) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (open ?? next.has(id)) next.delete(id);
      else next.add(id);
      saveCollapsed(next);
      return next;
    });

  const editing = draft !== null;
  const layout = editing ? { ...data.layout, ...draft, version: 1 as const } : data.layout;
  const hidden = new Set(layout.hidden);
  const shownGroups: Group[] = editing ? draft.groups : groups;

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const offline = data.nodes.filter((n) => !n.online);

  // Search filters tiles by name, also while editing, so one tile can be
  // found to change it. Editing still finds hidden tiles (shown faded), and
  // drags place tiles by their position in the full layout, so moving a match
  // keeps the tiles the search hides where they were.
  const searching = query.trim() !== "";
  const problems = !editing && problemsOnly;
  const matching = (key: string) => {
    const item = items.get(key);
    return !!item && (!searching || matchesSearch(item, layout, query));
  };
  const shown = (key: string) => {
    if (editing) return matching(key);
    const item = items.get(key);
    return !!item && !hidden.has(key) && matching(key) && (!problems || needsAttention(item, data));
  };
  const visibleCount = shownGroups.reduce((n, g) => n + g.items.filter(shown).length, 0);

  // The layout controls sit in the page header, next to the hub's name.
  const [headerSlot, setHeaderSlot] = useState<HTMLElement | null>(null);
  useEffect(() => setHeaderSlot(document.getElementById(HEADER_TOOLS_ID)), []);

  function addWidget(key: string) {
    update((d) => {
      const groups = d.groups.length ? d.groups : [{ id: "g-overview", title: "Overview", items: [] }];
      return { ...d, groups: groups.map((g, i) => (i === 0 ? { ...g, items: [key, ...g.items] } : g)) };
    });
  }

  function startEditing() {
    setError(null);
    setDraft({
      groups: groups.map(({ id, title, collapsed, columns, items }) => ({ id, title, collapsed, columns, items: [...items] })),
      hidden: [...data.layout.hidden],
      overrides: { ...data.layout.overrides },
      links: { ...(data.layout.links ?? {}) },
    });
  }

  function addLink(groupId: string, link: Link) {
    update((d) => {
      const key = newLinkKey(d.links);
      let groups = d.groups;
      if (!groups.some((g) => g.id === groupId)) groups = [...groups, { id: groupId, title: "Links", items: [] }];
      return {
        ...d,
        links: { ...d.links, [key]: link },
        groups: groups.map((g) => (g.id === groupId ? { ...g, items: [...g.items, key] } : g)),
      };
    });
  }

  function deleteLink(key: string) {
    update((d) => {
      const { [key]: _gone, ...links } = d.links;
      const { [key]: _o, ...overrides } = d.overrides;
      return {
        ...d,
        links,
        overrides,
        hidden: d.hidden.filter((k) => k !== key),
        groups: d.groups.map((g) => ({ ...g, items: g.items.filter((k) => k !== key) })),
      };
    });
  }

  async function save() {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      const saved = await api.saveLayout(toLayout(draft.groups, draft.hidden, draft.overrides, draft.links));
      onSaved(saved);
      setDraft(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the layout.");
    } finally {
      setSaving(false);
    }
  }

  function update(fn: (d: Draft) => Draft) {
    setDraft((d) => (d ? fn(d) : d));
  }

  // When a tile last moved to another section during this drag.
  const movedAt = useRef(0);

  function onDragStart(e: DragStartEvent) {
    movedAt.current = 0;
    setActiveId(String(e.active.id));
  }

  function onDragOver({ active, over }: DragOverEvent) {
    if (!over || !draft || isSection(active.id)) return;
    const from = findGroup(draft.groups, String(active.id));
    const to = findGroup(draft.groups, String(over.id));
    if (!from || !to || from.id === to.id) return;
    // Moving a tile to another section changes both sections' heights, which
    // can put the pointer back over the first one; without a pause the tile
    // would flip between them until React gives up.
    const now = performance.now();
    if (now - movedAt.current < SECTION_MOVE_PAUSE_MS) return;
    movedAt.current = now;
    const index = over.id === to.id ? to.items.length : to.items.indexOf(String(over.id));
    update((d) => ({ ...d, groups: moveItem(d.groups, String(active.id), to.id, index) }));
  }

  function onDragEnd({ active, over }: DragEndEvent) {
    setActiveId(null);
    if (!over || !draft) return;
    if (isSection(active.id)) {
      const from = String(active.id).slice(SECTION.length);
      const to = String(over.id).slice(SECTION.length);
      update((d) => ({ ...d, groups: moveSection(d.groups, from, to) }));
      return;
    }
    const group = findGroup(draft.groups, String(active.id));
    if (!group) return;
    // Dropped on another section before the drag moved it there (an empty
    // section, or within the pause after a move): it goes to that section's end
    // or to the tile it was dropped on.
    const target = findGroup(draft.groups, String(over.id));
    if (target && target.id !== group.id) {
      const at = over.id === target.id ? target.items.length : target.items.indexOf(String(over.id));
      update((d) => ({ ...d, groups: moveItem(d.groups, String(active.id), target.id, at) }));
      return;
    }
    const index = over.id === group.id ? group.items.length - 1 : group.items.indexOf(String(over.id));
    if (index >= 0 && group.items.indexOf(String(active.id)) !== index) {
      update((d) => ({ ...d, groups: moveItem(d.groups, String(active.id), group.id, index) }));
    }
  }

  const activeItem = activeId ? items.get(activeId) : undefined;

  return (
    <IconCdn.Provider value={data.hub.icon_cdn ?? null}>
      <UpdatesData.Provider value={{ summary: data.updates ?? null, waiting }}>
      <SecurityData.Provider value={data.security ?? null}>
      <ControlProvider enabled={data.hub.writable && data.hub.role === "primary" && !editing}>
      <main className={`page dashboard-page${editing ? " editing" : ""}${details ? " details" : ""}`}>
        <h1 className="visually-hidden" tabIndex={-1}>
          Dashboard
        </h1>
        <HubBanners hub={data.hub} />
        {offline.map((n) => (
          <div key={n.name} className="banner" data-tone="critical" role="status">
            {n.name} is offline (last seen {ago(n.last_seen)}). Its tiles show the last known data.
          </div>
        ))}
        {(data.alerts ?? [])
          .filter((a) => a.kind === "hot")
          .map((a) => (
            <div key={`hot-${a.node}`} className="banner" data-tone="warning" role="status">
              {a.node} is running hot: {Math.round(a.value ?? 0)} °C of {Math.round(a.max ?? 0)} °C.
            </div>
          ))}

        {headerSlot &&
          createPortal(
            editing ? (
              <>
                <button className="button primary" onClick={save} disabled={saving}>
                  {saving ? "Saving…" : "Save"}
                </button>
                <button className="button" onClick={() => setDraft(null)} disabled={saving}>
                  Cancel
                </button>
                <DropMenu
                  title="Add to the dashboard"
                  buttonClassName="button"
                  label={
                    <>
                      <PlusIcon /> <span className="header-tool-text">Add</span>
                    </>
                  }
                >
                  {(close) => (
                    <>
                      <button
                        className="menu-item"
                        role="menuitem"
                        onClick={() => {
                          close();
                          update((d) => ({
                            ...d,
                            groups: [...d.groups, { id: `g-${Date.now().toString(36)}`, title: "New group", items: [] }],
                          }));
                        }}
                      >
                        Group
                      </button>
                      <button
                        className="menu-item"
                        role="menuitem"
                        onClick={() => {
                          close();
                          setTileEdit({ newLinkIn: LINKS_GROUP });
                        }}
                      >
                        Link…
                      </button>
                      {!draft.groups.some((g) => g.items.includes(UPDATES_WIDGET)) && (
                        <button
                          className="menu-item"
                          role="menuitem"
                          onClick={() => {
                            close();
                            addWidget(UPDATES_WIDGET);
                          }}
                        >
                          Updates widget
                        </button>
                      )}
                      {!draft.groups.some((g) => g.items.includes(SECURITY_WIDGET)) && (
                        <button
                          className="menu-item"
                          role="menuitem"
                          onClick={() => {
                            close();
                            addWidget(SECURITY_WIDGET);
                          }}
                        >
                          Security widget
                        </button>
                      )}
                    </>
                  )}
                </DropMenu>
              </>
            ) : (
              <>
                <button
                  className="button"
                  onClick={startEditing}
                  disabled={!data.hub.writable}
                  title={data.hub.writable ? "Edit layout" : "Edit the layout on the primary hub"}
                  aria-label="Edit layout"
                >
                  <EditIcon /> <span className="header-tool-text">Edit</span>
                </button>
                {hidden.size > 0 && <span className="header-tool-note">{hidden.size} hidden</span>}
                <button
                  className="icon-button problems-toggle"
                  aria-pressed={problemsOnly}
                  onClick={() => setProblemsOnly(!problemsOnly)}
                  title={problemsOnly ? "Show every tile" : "Show only tiles that need attention"}
                  aria-label="Problems only"
                >
                  <FilterIcon />
                </button>
                {narrow && (
                  <button
                    className="icon-button details-toggle"
                    aria-pressed={details}
                    onClick={() => setDetails(!details)}
                    title={details ? "Hide tile details" : "Show tile details"}
                    aria-label="Tile details"
                  >
                    <ChartIcon off={!details} />
                  </button>
                )}
              </>
            ),
            headerSlot,
          )}

        {(editing || searching || problems || error) && (
          <div className="toolbar">
            {editing && (
              <span className="group-count">
                Drag tiles and sections by their handles. Hidden tiles are shown faded while editing.
              </span>
            )}
            {problems && (
              <span className="group-count" aria-live="polite">
                {visibleCount === 0
                  ? searching
                    ? "Problems only: none of the matching tiles need attention."
                    : "Problems only: nothing needs attention right now."
                  : `Problems only: ${visibleCount} ${visibleCount === 1 ? "tile needs" : "tiles need"} attention.`}{" "}
                <button className="link-button" onClick={() => setProblemsOnly(false)}>
                  Show all
                </button>
              </span>
            )}
            {searching && !problems && (
              <span className="group-count" aria-live="polite">
                {visibleCount} {visibleCount === 1 ? "match" : "matches"} for “{query.trim()}”
                {editing && visibleCount > 0 && (
                  <>
                    {" "}
                    <button className="link-button" onClick={() => onQuery("")}>
                      Show all tiles
                    </button>
                  </>
                )}
              </span>
            )}
            {error && (
              <span className="error-text" role="alert">
                {error}
              </span>
            )}
          </div>
        )}

        {items.size === 0 ? (
          <div className="empty">
            <p>No nodes yet.</p>
            <p>
              Register one on the hub with <code>ops-hub add-node NAME</code>, then start its agent.
            </p>
          </div>
        ) : (
          <div className="dash">
          <SectionNav
            onOpen={(id) => toggleCollapsed(id, true)}
            groups={shownGroups
              .map((g, index) => ({
                group: g,
                colour: (index % SECTION_COLOURS) + 1,
                health: sectionHealth(g.items.filter((k) => !hidden.has(k)).map((k) => items.get(k))),
              }))
              .filter(({ group }) => (editing && !searching) || group.items.some(shown))}
          />
          <div className="dash-main">
          <DndContext
            sensors={sensors}
            collisionDetection={collide}
            onDragStart={onDragStart}
            onDragOver={onDragOver}
            onDragEnd={onDragEnd}
            onDragCancel={() => setActiveId(null)}
          >
            {searching && !problems && visibleCount === 0 && (
              <div className="empty">
                <p>No tiles match “{query.trim()}”.</p>
                <button className="button" onClick={() => onQuery("")}>
                  Clear search
                </button>
              </div>
            )}
            <SortableContext items={shownGroups.map((g) => sectionId(g.id))} strategy={verticalListSortingStrategy}>
            {shownGroups.map((group, index) => {
              const visible = editing && !searching ? group.items : group.items.filter(shown);
              // Editing keeps empty sections as drop targets, unless a search
              // is narrowing the view.
              if ((!editing || searching) && visible.length === 0) return null;
              // A section holding one node's own tile: its container tiles
              // needn't repeat the node's name.
              const nodeTiles = visible.map((k) => items.get(k)).filter((i) => i?.kind === "node");
              const homeNode = nodeTiles.length === 1 && nodeTiles[0]?.kind === "node" ? nodeTiles[0].node.name : undefined;
              return (
                <GroupSection
                  key={group.id}
                  group={group}
                  colour={(index % SECTION_COLOURS) + 1}
                  editing={editing}
                  // Searching and editing show every section open, so matches
                  // and drop targets are never hidden.
                  collapsed={!editing && !searching && !problems && collapsed.has(group.id)}
                  onToggle={() => toggleCollapsed(group.id)}
                  count={visible.length}
                  health={sectionHealth(visible.filter((k) => !hidden.has(k)).map((k) => items.get(k)))}
                  onRename={(title) =>
                    update((d) => ({ ...d, groups: d.groups.map((g) => (g.id === group.id ? { ...g, title } : g)) }))
                  }
                  onColumns={(columns) =>
                    update((d) => ({
                      ...d,
                      groups: d.groups.map((g) => (g.id === group.id ? { ...g, columns } : g)),
                    }))
                  }
                  onDelete={
                    group.items.length === 0
                      ? () => update((d) => ({ ...d, groups: d.groups.filter((g) => g.id !== group.id) }))
                      : undefined
                  }
                  onAddLink={() => setTileEdit({ newLinkIn: group.id })}
                >
                  <SortableContext items={visible} strategy={rectSortingStrategy}>
                    {visible.map((key) => {
                      const item = items.get(key);
                      if (!item) return null;
                      return (
                        <SortableTile
                          key={key}
                          item={item}
                          homeNode={homeNode}
                          layout={layout}
                          editing={editing}
                          hidden={hidden.has(key)}
                          onToggleHidden={() =>
                            update((d) => ({
                              ...d,
                              hidden: d.hidden.includes(key) ? d.hidden.filter((k) => k !== key) : [...d.hidden, key],
                            }))
                          }
                          writable={data.hub.writable}
                          onConfigure={item.kind === "container" ? () => setConfiguring(key) : undefined}
                          onEdit={isBuiltIn(item) ? undefined : () => setTileEdit({ key })}
                          onRemove={
                            isBuiltIn(item)
                              ? () =>
                                  update((d) => ({
                                    ...d,
                                    hidden: d.hidden.filter((k) => k !== key),
                                    groups: d.groups.map((g) => ({ ...g, items: g.items.filter((k) => k !== key) })),
                                  }))
                              : undefined
                          }
                          onResize={() =>
                            update((d) => {
                              const current = sizeOf(item, { ...layout, overrides: d.overrides });
                              return { ...d, overrides: { ...d.overrides, [key]: { ...d.overrides[key], size: (item.kind === "node" ? NEXT_NODE_SIZE : NEXT_SIZE)[current] } } };
                            })
                          }
                        />
                      );
                    })}
                  </SortableContext>
                </GroupSection>
              );
            })}
            </SortableContext>
            <DragOverlay>
              {activeItem ? (
                <Tile
                  item={activeItem}
                  title={displayName(activeItem, layout)}
                  size={sizeOf(activeItem, layout)}
                  icon={iconOf(activeItem, layout)}
                  url={null}
                  hidden={false}
                  editing
                  className="drag-overlay"
                />
              ) : null}
            </DragOverlay>
          </DndContext>
          </div>
          </div>
        )}
        {configuring &&
          (() => {
            const item = items.get(configuring);
            if (!item || item.kind !== "container") return null;
            return (
              <WidgetDialog
                container={item.container}
                title={displayName(item, layout)}
                onClose={() => setConfiguring(null)}
                onSaved={() => {
                  setConfiguring(null);
                  onRefresh();
                }}
              />
            );
          })()}
        {tileEdit && draft && (
          <TileEditor
            edit={tileEdit}
            items={items}
            layout={layout}
            draft={draft}
            onClose={() => setTileEdit(null)}
            onLink={(key, link) => {
              if (key) update((d) => ({ ...d, links: { ...d.links, [key]: link } }));
              else if ("newLinkIn" in tileEdit) addLink(tileEdit.newLinkIn, link);
              setTileEdit(null);
            }}
            onDeleteLink={(key) => {
              deleteLink(key);
              setTileEdit(null);
            }}
            onOverride={(key, o) => {
              update((d) => {
                const overrides = { ...d.overrides };
                if (Object.keys(o).length) overrides[key] = o;
                else delete overrides[key];
                return { ...d, overrides };
              });
              setTileEdit(null);
            }}
          />
        )}
      </main>
      </ControlProvider>
      </SecurityData.Provider>
      </UpdatesData.Provider>
    </IconCdn.Provider>
  );
}

/** Which sections are collapsed is kept in this browser, so it survives
 * reloads and new sessions without needing the right to edit the layout. */
const COLLAPSED_KEY = "ops.collapsed-sections";

function loadCollapsed(): Set<string> {
  try {
    const raw = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) ?? "[]");
    return new Set(Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : []);
  } catch {
    return new Set();
  }
}

function saveCollapsed(ids: Set<string>) {
  try {
    window.localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...ids]));
  } catch {
    // Storage may be off (private browsing); collapsing still works for now.
  }
}
