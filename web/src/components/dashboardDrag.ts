// SPDX-License-Identifier: AGPL-3.0-or-later
/** Drag and drop on the dashboard while editing the layout. */
import { useRef, useState } from "react";
import {
  closestCorners,
  pointerWithin,
  type CollisionDetection,
  type DragEndEvent,
  type DragOverEvent,
  type DragStartEvent,
} from "@dnd-kit/core";
import { arrayMove } from "@dnd-kit/sortable";
import { findGroup, moveItem } from "../layout";
import type { Group } from "../types";
import { isSection, SECTION, type Draft } from "./dashboardState";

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

/** Drag and drop for the layout editor: tiles within and between sections,
 * and whole sections by their handles. */
export function useLayoutDrag(draft: Draft | null, update: (fn: (d: Draft) => Draft) => void) {
  const [activeId, setActiveId] = useState<string | null>(null);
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

  return { activeId, onDragStart, onDragOver, onDragEnd, onDragCancel: () => setActiveId(null) };
}
