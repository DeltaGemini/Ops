// SPDX-License-Identifier: AGPL-3.0-or-later

export function duration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "–";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d} d ${h} h`;
  if (h > 0) return `${h} h ${m} min`;
  return `${m} min`;
}

export function ago(timestamp: number | null, now = Date.now() / 1000): string {
  if (!timestamp) return "never";
  const s = Math.max(0, now - timestamp);
  if (s < 60) return "just now";
  return `${duration(s)} ago`;
}

/** "in 5 h 10 min", or "any moment now" once it's due. */
export function inTime(timestamp: number | null, now = Date.now() / 1000): string {
  if (!timestamp) return "–";
  const s = timestamp - now;
  if (s < 60) return "any moment now";
  return `in ${duration(s)}`;
}

/** Recent times as "2 h 5 min ago", older ones as a date and time. */
export function when(timestamp: number | null, now = Date.now() / 1000): string {
  if (!timestamp) return "–";
  return now - timestamp < 86400 ? ago(timestamp, now) : clock(timestamp);
}

export function clock(timestamp: number | null): string {
  if (!timestamp) return "–";
  return new Date(timestamp * 1000).toLocaleString(undefined, { hour12: false });
}

/** The date alone, for times days or months away. */
export function day(timestamp: number | null): string {
  if (!timestamp) return "–";
  return new Date(timestamp * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

const UNITS = ["B", "KB", "MB", "GB", "TB", "PB"];

/** Decimal (SI) byte sizes: 1 GB = 1000³ bytes. */
export function bytes(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "–";
  let i = 0;
  let v = n;
  while (v >= 1000 && i < UNITS.length - 1) {
    v /= 1000;
    i++;
  }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${UNITS[i]}`;
}

export function number(n: number | string | null | undefined): string {
  if (n == null) return "–";
  if (typeof n === "string") return n;
  return n.toLocaleString();
}

export function fanValue(value: number, unit: string): string {
  return unit === "%" ? `${Math.round(value)} %` : `${Math.round(value)} rpm`;
}

/** "a", "a and b", "a, b and c". */
export function listTags(items: string[]): string {
  return items.length < 2 ? (items[0] ?? "") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** " (12 of 40)" while an update check runs, once it knows how many images
 * it has; empty before that and on hubs older than 0.46. */
export function checkProgress(progress?: { done: number; total: number } | null): string {
  if (!progress || !progress.total) return "";
  return ` (${Math.min(progress.done, progress.total)} of ${progress.total})`;
}
