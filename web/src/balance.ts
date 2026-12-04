// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useState } from "react";
import type { Size } from "./types";

/** How much wider than the base tile width each size needs to be. */
const WIDTH_FACTOR: Record<Size, number> = { s: 1, strip: 1, m: 1.5, l: 2.1 };

/**
 * Columns for a section of `count` same-size tiles when `fit` tiles fit in
 * one row, chosen so rows come out even: 3 tiles show as one row of 3, or
 * as 3 rows of 1, never 2 then 1. Returns null to keep the normal grid.
 */
export function balancedColumns(count: number, fit: number): number | null {
  if (count < 1 || fit < 1) return null;
  if (count <= fit) return count;
  // A divisor of the count fills every row; take the widest that is at
  // least half a row, so tiles don't turn into a thin column.
  for (let n = fit; n >= Math.max(2, Math.ceil(fit / 2)); n--) if (count % n === 0) return n;
  // Otherwise spread the tiles over the fewest rows as evenly as possible.
  return Math.ceil(count / Math.ceil(count / fit));
}

function lengthPx(value: string, el: Element): number {
  const v = value.trim();
  const n = parseFloat(v);
  if (!Number.isFinite(n)) return 0;
  if (v.endsWith("rem")) return n * parseFloat(getComputedStyle(document.documentElement).fontSize || "16");
  if (v.endsWith("em")) return n * parseFloat(getComputedStyle(el).fontSize || "16");
  return n;
}

/**
 * Balanced columns for a section's grid element. Applies only when every
 * tile in it has the same width (small and strip tiles count as one);
 * mixed sizes keep the normal flowing grid.
 */
export function useBalancedColumns(el: HTMLElement | null, sizes: Size[]): number | null {
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => setWidth(entries[0]?.contentRect.width ?? 0));
    ro.observe(el);
    return () => ro.disconnect();
  }, [el]);
  // A strip tile is as wide as a small one, so they count as one size.
  const width1 = (s: Size): Size => (s === "strip" ? "s" : s);
  const size = sizes[0] && width1(sizes[0]);
  if (!el || !width || !size || sizes.some((s) => width1(s) !== size)) return null;
  const style = getComputedStyle(el);
  const tile = lengthPx(style.getPropertyValue("--ops-tile-min"), el) || 256;
  const gap = lengthPx(style.columnGap || "0", el);
  const fit = Math.max(1, Math.floor((width + gap) / (tile * WIDTH_FACTOR[size] + gap)));
  return balancedColumns(sizes.length, fit);
}
