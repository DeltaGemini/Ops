// SPDX-License-Identifier: AGPL-3.0-or-later
/** Shared by the dashboard and its pieces: section IDs, tile sizes and the edit draft. */
import { isBuiltIn, type Item } from "../layout";
import type { Group, Layout, Link, Size } from "../types";

/** Sections are dragged by their own handle; their drag ids carry this prefix
 * so they never mix with the tiles' drop targets. */
export const SECTION = "section:";
export const sectionId = (groupId: string) => `${SECTION}${groupId}`;
export const isSection = (id: unknown) => String(id).startsWith(SECTION);

export interface Draft {
  groups: Group[];
  hidden: string[];
  overrides: Layout["overrides"];
  links: Record<string, Link>;
}

/** Which tile's settings are open: an existing tile, or a new link for a group. */
export type Editing = { key: string } | { newLinkIn: string } | null;

/** Node tiles and the Updates widget start medium so their content fits;
 * everything else starts small. */
export function sizeOf(item: Item, layout: Layout): Size {
  return layout.overrides[item.key]?.size ?? (item.kind === "node" || isBuiltIn(item) ? "m" : "s");
}
