// SPDX-License-Identifier: AGPL-3.0-or-later
// Geometry for the combined temperature and fan chart, kept free of React so
// it can be tested.

import type { Point } from "./types";

export const VIEW_W = 600;
export const VIEW_H = 160;

/** A sample further than this many steps from the previous one starts a new
 * segment, so an offline period shows as a gap rather than a straight line. */
export const GAP_STEPS = 2.5;

/**
 * SVG path for one series, scaled so `max` sits at the top. Values above
 * max are clamped to a little over the top so they stay visible.
 */
export function linePath(points: Point[], max: number | null, since: number, until: number, step: number): string {
  if (!max || max <= 0 || points.length === 0 || until <= since) return "";
  const x = (t: number) => ((t - since) / (until - since)) * VIEW_W;
  const y = (v: number) => VIEW_H - (Math.min(Math.max(v / max, 0), 1.02) * (VIEW_H - 8) + 4);
  let d = "";
  let prev: number | null = null;
  for (const [t, v] of points) {
    if (t < since || t > until || !Number.isFinite(v)) continue;
    const jump = prev === null || t - prev > step * GAP_STEPS;
    d += `${jump ? "M" : "L"}${x(t).toFixed(1)},${y(v).toFixed(1)}`;
    prev = t;
  }
  return d;
}

/** Number of separate segments in a path (for tests and empty-state checks). */
export function segments(d: string): number {
  return (d.match(/M/g) ?? []).length;
}

/** Tick labels along the bottom for a window. */
export function timeTicks(since: number, until: number, count = 4): { x: number; label: string }[] {
  const span = until - since;
  const long = span > 2 * 86400;
  return Array.from({ length: count + 1 }, (_, i) => {
    const t = since + (span * i) / count;
    const d = new Date(t * 1000);
    const label = long
      ? d.toLocaleDateString(undefined, { weekday: "short", day: "numeric" })
      : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
    return { x: (i / count) * 100, label };
  });
}
