// SPDX-License-Identifier: AGPL-3.0-or-later
import { useMemo, useState } from "react";
import {
  closestCorners,
  type CollisionDetection,
  DndContext,
  DragOverlay,
  KeyboardSensor,
  PointerSensor,
  useDroppable,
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
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { api, ApiError } from "../api";
import { useBalancedColumns } from "../balance";
import { ago } from "../format";
import { TakeOverButton, TakeoverBanner } from "./ControlBanners";
import { ControlProvider } from "./ContainerControls";
import {
  collectItems,
  displayName,
  findGroup,
  iconOf,
  LINKS_GROUP,
  matchesSearch,
  mergeLayout,
  moveItem,
  newLinkKey,
  toLayout,
  UPDATES_WIDGET,
  SECURITY_WIDGET,
  isBuiltIn,
  urlOf,
  waitingUpdates,
  type Item,
  sectionHealth,
} from "../layout";
import type { Dashboard as DashboardData, Group, ItemOverride, Layout, Link, Size } from "../types";
import { IconCdn } from "./AppIcon";
import { EditIcon, EyeIcon, GripIcon, KeyIcon, PlusIcon, ResizeIcon, TrashIcon, ChevronIcon } from "./Icons";
import { LinkDialog, TileSettingsDialog } from "./TileDialog";
import { SecurityData, Tile, UpdatesData } from "./Tiles";
import { WidgetDialog } from "./WidgetDialog";
import { useNarrow } from "../narrow";

const DETAILS_KEY = "ops.phone-details";

/** On a phone, container tiles show only their name, state and updates
 * unless the owner asks for details; remembered per browser. */
function usePhoneDetails(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return window.localStorage.getItem(DETAILS_KEY) === "1";
    } catch {
      return false;
    }
  });
  return [
    on,
    (next: boolean) => {
      setOn(next);
      try {
        window.localStorage.setItem(DETAILS_KEY, next ? "1" : "0");
      } catch {
        /* private mode: just for this visit */
      }
    },
  ];
}

const NEXT_SIZE: Record<Size, Size> = { s: "m", m: "l", l: "s", strip: "s" };
/** Node tiles also have the compact strip: s, m, l, strip, then s again. */
const NEXT_NODE_SIZE: Record<Size, Size> = { s: "m", m: "l", l: "strip", strip: "s" };

/** Sections are dragged by their own handle; their drag ids carry this prefix
 * so they never mix with the tiles' drop targets. */
const SECTION = "section:";
export const sectionId = (groupId: string) => `${SECTION}${groupId}`;
const isSection = (id: unknown) => String(id).startsWith(SECTION);

/** A dragged section only lands on sections; a dragged tile only on tiles and groups. */
export const collide: CollisionDetection = (args) =>
  closestCorners({
    ...args,
    droppableContainers: args.droppableContainers.filter((c) => isSection(c.id) === isSection(args.active.id)),
  });

/** Moves a section to where another one is. Returns a new array. */
export function moveSection(groups: Group[], from: string, to: string): Group[] {
  const a = groups.findIndex((g) => g.id === from);
  const b = groups.findIndex((g) => g.id === to);
  if (a < 0 || b < 0 || a === b) return groups;
  return arrayMove(groups, a, b);
}

/** Section colours repeat after this many sections. */
const SECTION_COLOURS = 8;

interface Draft {
  groups: Group[];
  hidden: string[];
  overrides: Layout["overrides"];
  links: Record<string, Link>;
}

/** Which tile's settings are open: an existing tile, or a new link for a group. */
type Editing = { key: string } | { newLinkIn: string } | null;

interface Props {
  data: DashboardData;
  onSaved: (layout: Layout) => void;
  onRefresh: () => void;
  /** The header's search box filters the tiles by name. */
  query: string;
  onQuery: (q: string) => void;
}

/** Node tiles and the Updates widget start medium so their content fits;
 * everything else starts small. */
export function sizeOf(item: Item, layout: Layout): Size {
  return layout.overrides[item.key]?.size ?? (item.kind === "node" || isBuiltIn(item) ? "m" : "s");
}

export function Dashboard({ data, onSaved, onRefresh, query, onQuery }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const narrow = useNarrow();
  const [details, setDetails] = usePhoneDetails();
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

  // Search filters tiles by name. It is off while editing, so dragging always
  // works on the full layout.
  const searching = !editing && query.trim() !== "";
  const shown = (key: string) => {
    const item = items.get(key);
    return !!item && !hidden.has(key) && (!searching || matchesSearch(item, layout, query));
  };
  const visibleCount = editing ? 0 : shownGroups.reduce((n, g) => n + g.items.filter(shown).length, 0);

  function startEditing() {
    setError(null);
    onQuery("");
    setDraft({
      groups: groups.map(({ id, title, collapsed, items }) => ({ id, title, collapsed, items: [...items] })),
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

  function onDragStart(e: DragStartEvent) {
    setActiveId(String(e.active.id));
  }

  function onDragOver({ active, over }: DragOverEvent) {
    if (!over || !draft || isSection(active.id)) return;
    const from = findGroup(draft.groups, String(active.id));
    const to = findGroup(draft.groups, String(over.id));
    if (!from || !to || from.id === to.id) return;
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

        <div className="toolbar">
          {editing ? (
            <>
              <button className="button primary" onClick={save} disabled={saving}>
                {saving ? "Saving…" : "Save layout"}
              </button>
              <button className="button" onClick={() => setDraft(null)} disabled={saving}>
                Cancel
              </button>
              <button
                className="button"
                onClick={() =>
                  update((d) => ({
                    ...d,
                    groups: [...d.groups, { id: `g-${Date.now().toString(36)}`, title: "New group", items: [] }],
                  }))
                }
              >
                Add group
              </button>
              <button className="button" onClick={() => setTileEdit({ newLinkIn: LINKS_GROUP })}>
                <PlusIcon /> Add link
              </button>
              {!draft.groups.some((g) => g.items.includes(UPDATES_WIDGET)) && (
                <button
                  className="button"
                  onClick={() =>
                    update((d) => {
                      const groups = d.groups.length ? d.groups : [{ id: "g-overview", title: "Overview", items: [] }];
                      return {
                        ...d,
                        groups: groups.map((g, i) => (i === 0 ? { ...g, items: [UPDATES_WIDGET, ...g.items] } : g)),
                      };
                    })
                  }
                >
                  <PlusIcon /> Add Updates widget
                </button>
              )}
              {!draft.groups.some((g) => g.items.includes(SECURITY_WIDGET)) && (
                <button
                  className="button"
                  onClick={() =>
                    update((d) => {
                      const groups = d.groups.length ? d.groups : [{ id: "g-overview", title: "Overview", items: [] }];
                      return {
                        ...d,
                        groups: groups.map((g, i) => (i === 0 ? { ...g, items: [SECURITY_WIDGET, ...g.items] } : g)),
                      };
                    })
                  }
                >
                  <PlusIcon /> Add Security widget
                </button>
              )}
              <span className="group-count">
                Drag tiles and sections by their handles. Hidden tiles are shown faded while editing.
              </span>
            </>
          ) : (
            <>
              <button
                className="button"
                onClick={startEditing}
                disabled={!data.hub.writable}
                title={data.hub.writable ? undefined : "Edit the layout on the primary hub"}
              >
                <EditIcon /> Edit layout
              </button>
              {narrow && (
                <button className="button" aria-pressed={details} onClick={() => setDetails(!details)}>
                  {details ? "Fewer details" : "More details"}
                </button>
              )}
              {hidden.size > 0 && <span className="group-count">{hidden.size} hidden</span>}
              {searching && (
                <span className="group-count" aria-live="polite">
                  {visibleCount} {visibleCount === 1 ? "match" : "matches"} for “{query.trim()}”
                </span>
              )}
            </>
          )}
          {error && (
            <span className="error-text" role="alert">
              {error}
            </span>
          )}
        </div>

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
              .filter(({ group }) => editing || group.items.some(shown))}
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
            {searching && visibleCount === 0 && (
              <div className="empty">
                <p>No tiles match “{query.trim()}”.</p>
                <button className="button" onClick={() => onQuery("")}>
                  Clear search
                </button>
              </div>
            )}
            <SortableContext items={shownGroups.map((g) => sectionId(g.id))} strategy={verticalListSortingStrategy}>
            {shownGroups.map((group, index) => {
              const visible = editing ? group.items : group.items.filter(shown);
              if (!editing && visible.length === 0) return null;
              return (
                <GroupSection
                  key={group.id}
                  group={group}
                  colour={(index % SECTION_COLOURS) + 1}
                  editing={editing}
                  // Searching and editing show every section open, so matches
                  // and drop targets are never hidden.
                  collapsed={!editing && !searching && collapsed.has(group.id)}
                  onToggle={() => toggleCollapsed(group.id)}
                  count={visible.length}
                  health={sectionHealth(visible.filter((k) => !hidden.has(k)).map((k) => items.get(k)))}
                  onRename={(title) =>
                    update((d) => ({ ...d, groups: d.groups.map((g) => (g.id === group.id ? { ...g, title } : g)) }))
                  }
                  onDelete={
                    group.items.length === 0
                      ? () => update((d) => ({ ...d, groups: d.groups.filter((g) => g.id !== group.id) }))
                      : undefined
                  }
                  onAddLink={() => setTileEdit({ newLinkIn: group.id })}
                  sizes={visible.flatMap((k) => {
                    const it = items.get(k);
                    return it ? [sizeOf(it, layout)] : [];
                  })}
                >
                  <SortableContext items={visible} strategy={rectSortingStrategy}>
                    {visible.map((key) => {
                      const item = items.get(key);
                      if (!item) return null;
                      return (
                        <SortableTile
                          key={key}
                          item={item}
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

interface TileEditorProps {
  edit: NonNullable<Editing>;
  items: Map<string, Item>;
  layout: Layout;
  draft: Draft;
  onClose: () => void;
  onLink: (key: string | null, link: Link) => void;
  onDeleteLink: (key: string) => void;
  onOverride: (key: string, override: ItemOverride) => void;
}

function TileEditor({ edit, items, layout, draft, onClose, onLink, onDeleteLink, onOverride }: TileEditorProps) {
  if ("newLinkIn" in edit) {
    return <LinkDialog link={null} onSave={(l) => onLink(null, l)} onClose={onClose} />;
  }
  const item = items.get(edit.key);
  if (!item || isBuiltIn(item)) return null;
  if (item.kind === "link") {
    return (
      <LinkDialog
        link={draft.links[edit.key] ?? item.link}
        onSave={(l) => onLink(edit.key, l)}
        onDelete={() => onDeleteLink(edit.key)}
        onClose={onClose}
      />
    );
  }
  const defaults: Layout = { ...layout, overrides: {} };
  return (
    <TileSettingsDialog
      name={displayName(item, defaults)}
      kind={item.kind}
      override={draft.overrides[edit.key]}
      defaultIcon={iconOf(item, defaults)}
      defaultUrl={urlOf(item, defaults)}
      onSave={(o) => onOverride(edit.key, o)}
      onClose={onClose}
    />
  );
}

/** A column of section buttons beside the dashboard. Hidden unless the
 * theme shows it (--ops-section-nav), and on narrow screens. */
function SectionNav({
  groups,
  onOpen,
}: {
  groups: { group: Group; colour: number; health: "critical" | "warning" | null }[];
  onOpen: (id: string) => void;
}) {
  if (groups.length < 2) return null;
  return (
    <nav className="section-nav" aria-label="Sections">
      <ul>
        {groups.map(({ group, colour, health }) => (
          <li key={group.id}>
            <button
              className="section-nav-item"
              data-section={colour}
              onClick={() => {
                // A collapsed section opens when its button is used.
                onOpen(group.id);
                requestAnimationFrame(() =>
                  document.getElementById(`section-${group.id}`)?.scrollIntoView({ behavior: "smooth", block: "start" }),
                );
              }}
            >
              <span className="section-nav-label">{group.title || "Untitled"}</span>
              {health && (
                <span className="section-dot" data-health={health} title={health === "critical" ? "Something here is unhealthy" : "Something here needs a look"}>
                  <span className="visually-hidden">{health === "critical" ? "(unhealthy)" : "(warning)"}</span>
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}

interface GroupProps {
  group: Group;
  /** Which section colour (1 to 8) the theme gives this section. */
  colour: number;
  editing: boolean;
  collapsed: boolean;
  onToggle: () => void;
  /** Tiles in the section, and its worst problem, shown while collapsed. */
  count: number;
  health: "critical" | "warning" | null;
  onRename: (title: string) => void;
  onDelete?: () => void;
  onAddLink: () => void;
  /** Sizes of the tiles shown, for balanced rows. */
  sizes: Size[];
  children: React.ReactNode;
}

function GroupSection({
  group,
  colour,
  editing,
  collapsed,
  onToggle,
  count,
  health,
  onRename,
  onDelete,
  onAddLink,
  sizes,
  children,
}: GroupProps) {
  const { setNodeRef } = useDroppable({ id: group.id });
  const [gridEl, setGridEl] = useState<HTMLDivElement | null>(null);
  const columns = useBalancedColumns(collapsed ? null : gridEl, sizes);
  // A lone tile left over on the last row spans the whole row.
  const lone = columns != null && columns > 1 && sizes.length % columns === 1;
  const sortable = useSortable({ id: sectionId(group.id), disabled: !editing });
  return (
    <section
      ref={(el) => {
        sortable.setNodeRef(el);
        if (el) {
          el.style.transform = CSS.Translate.toString(sortable.transform) ?? "";
          el.style.transition = sortable.transition ?? "";
        }
      }}
      id={`section-${group.id}`}
      className={`group${sortable.isDragging ? " dragging" : ""}${collapsed ? " collapsed" : ""}`}
      data-section={colour}
      aria-label={group.title || "Group"}
    >
      <div className="group-head">
        {editing ? (
          <>
            <button
              className="icon-button drag-handle"
              ref={sortable.setActivatorNodeRef}
              aria-label={`Move section ${group.title || ""}`.trim()}
              title="Drag to move this section"
              {...sortable.attributes}
              {...sortable.listeners}
            >
              <GripIcon />
            </button>
            <label className="visually-hidden" htmlFor={`title-${group.id}`}>
              Group name
            </label>
            <input
              id={`title-${group.id}`}
              className="group-title-input"
              value={group.title}
              maxLength={80}
              onChange={(e) => onRename(e.target.value)}
            />
            <button
              className="icon-button"
              onClick={onAddLink}
              aria-label={`Add a link to ${group.title || "this group"}`}
              title="Add a link to this group"
            >
              <PlusIcon />
            </button>
            {onDelete && (
              <button className="icon-button" onClick={onDelete} aria-label="Delete empty group" title="Delete empty group">
                <TrashIcon />
              </button>
            )}
          </>
        ) : (
          <h2 className="group-title">
            <button
              className="group-toggle"
              aria-expanded={!collapsed}
              aria-controls={`grid-${group.id}`}
              title={collapsed ? "Show this section" : "Hide this section"}
              onClick={onToggle}
            >
              <span className="group-chevron">
                <ChevronIcon />
              </span>
              <span className="group-title-text">{group.title || "Untitled"}</span>
              {collapsed && (
                <span className="group-folded">
                  {count} tile{count === 1 ? "" : "s"}
                  {health && (
                    <span
                      className="section-dot"
                      data-health={health}
                      title={health === "critical" ? "Something here is unhealthy" : "Something here needs a look"}
                    >
                      <span className="visually-hidden">{health === "critical" ? "(unhealthy)" : "(warning)"}</span>
                    </span>
                  )}
                </span>
              )}
            </button>
          </h2>
        )}
      </div>
      <div
        className={`grid${columns != null ? " balanced" : ""}${lone ? " lone" : ""}`}
        id={`grid-${group.id}`}
        ref={(el) => {
          setNodeRef(el);
          setGridEl(el);
        }}
        hidden={collapsed}
        style={columns != null ? { gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` } : undefined}
      >
        {children}
      </div>
    </section>
  );
}

interface SortableTileProps {
  item: Item;
  layout: Layout;
  editing: boolean;
  hidden: boolean;
  writable: boolean;
  onToggleHidden: () => void;
  onResize: () => void;
  onConfigure?: () => void;
  onEdit?: () => void;
  onRemove?: () => void;
}

function SortableTile({ item, layout, editing, hidden, writable, onToggleHidden, onResize, onConfigure, onEdit, onRemove }: SortableTileProps) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id: item.key,
    disabled: !editing,
  });
  const url = urlOf(item, layout);
  const title = displayName(item, layout);

  return (
    <div
      ref={(el) => {
        setNodeRef(el);
        if (el) {
          el.style.transform = CSS.Translate.toString(transform) ?? "";
          el.style.transition = transition ?? "";
        }
      }}
      className={`sortable size-wrap-${sizeOf(item, layout)}`}
    >
      <Tile
        item={item}
        title={title}
        size={sizeOf(item, layout)}
        writable={writable}
        url={url}
        icon={iconOf(item, layout)}
        hidden={hidden}
        editing={editing}
        className={isDragging ? "dragging" : ""}
        tools={
          editing ? (
            <div className="tile-tools">
              <button
                className="icon-button drag-handle"
                ref={setActivatorNodeRef}
                aria-label={`Move ${title}`}
                {...attributes}
                {...listeners}
              >
                <GripIcon />
              </button>
              <button className="icon-button" onClick={onResize} aria-label={`Change size of ${title}`} title="Change size">
                <ResizeIcon />
              </button>
              {onEdit && (
                <button
                  className="icon-button"
                  onClick={onEdit}
                  aria-label={`Settings for ${title}`}
                  title={item.kind === "link" ? "Edit link" : "Name, icon and address"}
                >
                  <EditIcon />
                </button>
              )}
              {onRemove && (
                <button className="icon-button" onClick={onRemove} aria-label={`Remove ${title}`} title="Remove from the dashboard">
                  <TrashIcon />
                </button>
              )}
              {onConfigure && (
                <button
                  className="icon-button"
                  onClick={onConfigure}
                  aria-label={`Widget settings for ${title}`}
                  title="Widget settings and API key"
                >
                  <KeyIcon />
                </button>
              )}
              <button
                className="icon-button"
                onClick={onToggleHidden}
                aria-label={hidden ? `Show ${title}` : `Hide ${title}`}
                aria-pressed={hidden}
                title={hidden ? "Show" : "Hide"}
              >
                <EyeIcon off={hidden} />
              </button>
            </div>
          ) : undefined
        }
      />
    </div>
  );
}

/** What the other hub is doing: on a standby, the primary it takes its
 * setup from; on a primary, any standby that has stopped checking in. */
function HubBanners({ hub }: { hub: DashboardData["hub"] }) {
  const p = hub.primary;
  const event = hub.control?.event;
  if (event === "superseded" || (event === "took_over" && hub.writable)) return <TakeoverBanner hub={hub} />;
  if (p) {
    const primaryName = p.name ?? "the primary";
    if (!p.reachable) {
      return (
        <div className="banner" data-tone="critical" role="status">
          This standby can't reach {primaryName}
          {p.last_checkin_at ? ` (last check-in ${ago(p.last_checkin_at)})` : ""}. It still shows live data from the agents and
          sends alerts, if ntfy is set up. Changes wait until {primaryName} is back, or until you take over here.{" "}
          <TakeOverButton hub={hub} />
          {p.error && <span className="banner-detail">{p.error}</span>}
        </div>
      );
    }
    return (
      <div className="banner" data-tone="warning" role="status">
        This is the standby hub. It shows live data from the agents and copies its setup from {primaryName}
        {p.last_setup_at ? ` (last copy ${ago(p.last_setup_at)})` : " (waiting for the first copy)"}. Make changes on{" "}
        {primaryName}. <TakeOverButton hub={hub} />
      </div>
    );
  }
  if (!hub.writable) {
    return (
      <div className="banner" data-tone="warning" role="status">
        This is the standby hub. It shows live data from the agents; make changes on the primary.
      </div>
    );
  }
  return (
    <>
      {(hub.standbys ?? [])
        .filter((s) => s.last_checkin_at !== null && !s.online)
        .map((s) => (
          <div key={s.peer} className="banner" data-tone="warning" role="status">
            Standby hub {s.name} hasn't checked in since {ago(s.last_checkin_at)}. If this hub fails, nothing takes
            over its alerts.
          </div>
        ))}
    </>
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
