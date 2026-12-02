// SPDX-License-Identifier: AGPL-3.0-or-later
import { useMemo, useState } from "react";
import {
  closestCorners,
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
import { rectSortingStrategy, SortableContext, sortableKeyboardCoordinates, useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { api, ApiError } from "../api";
import { ago } from "../format";
import { collectItems, displayName, findGroup, mergeLayout, moveItem, toLayout, type Item } from "../layout";
import type { Dashboard as DashboardData, Group, Layout, Size } from "../types";
import { EditIcon, EyeIcon, GripIcon, KeyIcon, ResizeIcon, TrashIcon } from "./Icons";
import { Tile } from "./Tiles";
import { WidgetDialog } from "./WidgetDialog";

const NEXT_SIZE: Record<Size, Size> = { s: "m", m: "l", l: "s" };

interface Draft {
  groups: Group[];
  hidden: string[];
  overrides: Layout["overrides"];
}

interface Props {
  data: DashboardData;
  onSaved: (layout: Layout) => void;
  onRefresh: () => void;
}

/** Node tiles start medium so their chart fits; everything else starts small. */
export function sizeOf(item: Item, layout: Layout): Size {
  return layout.overrides[item.key]?.size ?? (item.kind === "node" ? "m" : "s");
}

export function Dashboard({ data, onSaved, onRefresh }: Props) {
  const items = useMemo(() => collectItems(data.nodes), [data.nodes]);
  const groups = useMemo(() => mergeLayout(data.layout, items), [data.layout, items]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState<string | null>(null);

  const editing = draft !== null;
  const layout = editing ? { ...data.layout, ...draft, version: 1 as const } : data.layout;
  const hidden = new Set(layout.hidden);
  const shownGroups: Group[] = editing ? draft.groups : groups;

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const offline = data.nodes.filter((n) => !n.online);

  function startEditing() {
    setError(null);
    setDraft({
      groups: groups.map(({ id, title, collapsed, items }) => ({ id, title, collapsed, items: [...items] })),
      hidden: [...data.layout.hidden],
      overrides: { ...data.layout.overrides },
    });
  }

  async function save() {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      const saved = await api.saveLayout(toLayout(draft.groups, draft.hidden, draft.overrides));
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
    if (!over || !draft) return;
    const from = findGroup(draft.groups, String(active.id));
    const to = findGroup(draft.groups, String(over.id));
    if (!from || !to || from.id === to.id) return;
    const index = over.id === to.id ? to.items.length : to.items.indexOf(String(over.id));
    update((d) => ({ ...d, groups: moveItem(d.groups, String(active.id), to.id, index) }));
  }

  function onDragEnd({ active, over }: DragEndEvent) {
    setActiveId(null);
    if (!over || !draft) return;
    const group = findGroup(draft.groups, String(active.id));
    if (!group) return;
    const index = over.id === group.id ? group.items.length - 1 : group.items.indexOf(String(over.id));
    if (index >= 0 && group.items.indexOf(String(active.id)) !== index) {
      update((d) => ({ ...d, groups: moveItem(d.groups, String(active.id), group.id, index) }));
    }
  }

  const activeItem = activeId ? items.get(activeId) : undefined;

  return (
    <main className={`page${editing ? " editing" : ""}`}>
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
            <span className="group-count">Drag tiles by their handle. Hidden tiles are shown faded while editing.</span>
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
            {hidden.size > 0 && <span className="group-count">{hidden.size} hidden</span>}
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
        <DndContext
          sensors={sensors}
          collisionDetection={closestCorners}
          onDragStart={onDragStart}
          onDragOver={onDragOver}
          onDragEnd={onDragEnd}
          onDragCancel={() => setActiveId(null)}
        >
          {shownGroups.map((group) => {
            const visible = editing ? group.items : group.items.filter((k) => !hidden.has(k));
            if (!editing && visible.length === 0) return null;
            return (
              <GroupSection
                key={group.id}
                group={group}
                editing={editing}
                onRename={(title) =>
                  update((d) => ({ ...d, groups: d.groups.map((g) => (g.id === group.id ? { ...g, title } : g)) }))
                }
                onDelete={
                  group.items.length === 0
                    ? () => update((d) => ({ ...d, groups: d.groups.filter((g) => g.id !== group.id) }))
                    : undefined
                }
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
                        onResize={() =>
                          update((d) => {
                            const current = sizeOf(item, { ...layout, overrides: d.overrides });
                            return { ...d, overrides: { ...d.overrides, [key]: { ...d.overrides[key], size: NEXT_SIZE[current] } } };
                          })
                        }
                      />
                    );
                  })}
                </SortableContext>
              </GroupSection>
            );
          })}
          <DragOverlay>
            {activeItem ? (
              <Tile
                item={activeItem}
                title={displayName(activeItem, layout)}
                size={sizeOf(activeItem, layout)}
                url={null}
                hidden={false}
                editing
                className="drag-overlay"
              />
            ) : null}
          </DragOverlay>
        </DndContext>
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
    </main>
  );
}

interface GroupProps {
  group: Group;
  editing: boolean;
  onRename: (title: string) => void;
  onDelete?: () => void;
  children: React.ReactNode;
}

function GroupSection({ group, editing, onRename, onDelete, children }: GroupProps) {
  const { setNodeRef } = useDroppable({ id: group.id });
  return (
    <section className="group" aria-label={group.title || "Group"}>
      <div className="group-head">
        {editing ? (
          <>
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
            {onDelete && (
              <button className="icon-button" onClick={onDelete} aria-label="Delete empty group" title="Delete empty group">
                <TrashIcon />
              </button>
            )}
          </>
        ) : (
          <h2 className="group-title">{group.title}</h2>
        )}
      </div>
      <div className="grid" ref={setNodeRef}>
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
}

function SortableTile({ item, layout, editing, hidden, writable, onToggleHidden, onResize, onConfigure }: SortableTileProps) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id: item.key,
    disabled: !editing,
  });
  const override = layout.overrides[item.key];
  const url = override?.url ?? (item.kind === "container" ? item.container.url : null);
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

/** What the other hub is doing: on a standby, the primary it copies; on a
 * primary, any standby that has stopped copying. */
function HubBanners({ hub }: { hub: DashboardData["hub"] }) {
  const p = hub.primary;
  if (p) {
    const primaryName = p.name ?? "the primary";
    if (!p.reachable) {
      return (
        <div className="banner" data-tone="critical" role="status">
          This standby can't reach {primaryName}
          {p.last_copy_at ? ` (last copy ${ago(p.last_copy_at)})` : ""}. It shows what agents report to it directly. Nothing can
          be changed until {primaryName} is back.
          {p.error && <span className="banner-detail">{p.error}</span>}
        </div>
      );
    }
    return (
      <div className="banner" data-tone="warning" role="status">
        This is the standby hub. It mirrors {primaryName} and is read-only
        {p.last_copy_at ? ` (last copy ${ago(p.last_copy_at)})` : " (waiting for the first copy)"}. Make changes on{" "}
        {primaryName}.
      </div>
    );
  }
  if (!hub.writable) {
    return (
      <div className="banner" data-tone="warning" role="status">
        This is the standby hub. It mirrors the primary and is read-only.
      </div>
    );
  }
  return (
    <>
      {(hub.standbys ?? [])
        .filter((s) => s.last_copy_at !== null && !s.online)
        .map((s) => (
          <div key={s.peer} className="banner" data-tone="warning" role="status">
            Standby hub {s.name} hasn't copied this hub's database since {ago(s.last_copy_at)}. If this hub fails, the
            standby's view will be out of date.
          </div>
        ))}
    </>
  );
}
