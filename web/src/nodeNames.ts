// SPDX-License-Identifier: AGPL-3.0-or-later
// The name shown for a node. The owner sets it as the name of the node's
// tile; it is used everywhere a node is named. The node's id (from
// `ops-hub add-node`) stays in keys, API calls and commands.

import { createContext, useContext } from "react";
import type { Layout } from "./types";

/** Turns a node's id into the name to show. */
export type NodeName = (id: string) => string;

/** For text helpers used without a layout: shows the id. */
export const nodeId: NodeName = (id) => id;

export function nodeNames(layout: Pick<Layout, "overrides"> | null | undefined): NodeName {
  return (id) => layout?.overrides[`node:${id}`]?.title?.trim() || id;
}

/** Provided by the app from the saved layout. */
export const NodeNames = createContext<NodeName>(nodeId);

export const useNodeName = () => useContext(NodeNames);
