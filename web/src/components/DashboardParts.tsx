// SPDX-License-Identifier: AGPL-3.0-or-later
/** Pieces of the dashboard: sections with their tiles, the section nav, the tile editor and hub banners. */
import { useCallback, useLayoutEffect, useRef } from "react";
import { useDroppable } from "@dnd-kit/core";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ago } from "../format";
import { TakeOverButton, TakeoverBanner } from "./ControlBanners";
import { displayName, iconOf, isBuiltIn, urlOf, type Item } from "../layout";
import type { Dashboard as DashboardData, Group, ItemOverride, Layout, Link } from "../types";
import { EditIcon, EyeIcon, GripIcon, KeyIcon, PlusIcon, ResizeIcon, TrashIcon, ChevronIcon } from "./Icons";
import { LinkDialog, TileSettingsDialog } from "./TileDialog";
import { Tile } from "./Tiles";
import { sectionId, sizeOf, type Draft, type Editing } from "./dashboardState";

export interface TileEditorProps {
  edit: NonNullable<Editing>;
  items: Map<string, Item>;
  layout: Layout;
  draft: Draft;
  onClose: () => void;
  onLink: (key: string | null, link: Link) => void;
  onDeleteLink: (key: string) => void;
  onOverride: (key: string, override: ItemOverride) => void;
}

export function TileEditor({ edit, items, layout, draft, onClose, onLink, onDeleteLink, onOverride }: TileEditorProps) {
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
export function SectionNav({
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

const COLUMN_CHOICES = [1, 2, 3, 4, 5, 6, 7, 8];

export interface GroupProps {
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
  /** Sets the most tiles on a row; null for the automatic columns. */
  onColumns: (columns: number | null) => void;
  onDelete?: () => void;
  onAddLink: () => void;
  children: React.ReactNode;
}

export function GroupSection({
  group,
  colour,
  editing,
  collapsed,
  onToggle,
  count,
  health,
  onRename,
  onColumns,
  onDelete,
  onAddLink,
  children,
}: GroupProps) {
  const columns = group.columns ?? null;
  const { setNodeRef } = useDroppable({ id: group.id });
  // A stable ref: a new function on every render would make dnd-kit forget
  // and re-measure the drop zone each time, which loops while dragging.
  const grid = useRef<HTMLDivElement | null>(null);
  const setGridRef = useCallback(
    (el: HTMLDivElement | null) => {
      grid.current = el;
      setNodeRef(el);
    },
    [setNodeRef],
  );
  useLayoutEffect(() => {
    const el = grid.current;
    if (!el) return;
    if (columns) el.style.setProperty("--ops-section-columns", String(columns));
    else el.style.removeProperty("--ops-section-columns");
  }, [columns]);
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
            <label className="group-columns" title="Most tiles on one row (fewer on narrow screens)">
              <span className="visually-hidden">Tiles per row in {group.title || "this group"}</span>
              <select
                value={columns ?? ""}
                onChange={(e) => onColumns(e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">Auto per row</option>
                {COLUMN_CHOICES.map((n) => (
                  <option key={n} value={n}>
                    {n} per row
                  </option>
                ))}
              </select>
            </label>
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
        className="grid"
        id={`grid-${group.id}`}
        data-columns={columns ?? undefined}
        ref={setGridRef}
        hidden={collapsed}
      >
        {children}
      </div>
    </section>
  );
}

export interface SortableTileProps {
  item: Item;
  /** The node whose own tile is in the same section. */
  homeNode?: string;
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

export function SortableTile({ item, homeNode, layout, editing, hidden, writable, onToggleHidden, onResize, onConfigure, onEdit, onRemove }: SortableTileProps) {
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
        homeNode={homeNode}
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
export function HubBanners({ hub }: { hub: DashboardData["hub"] }) {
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
