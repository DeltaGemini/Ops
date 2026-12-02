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

export function clock(timestamp: number | null): string {
  if (!timestamp) return "–";
  return new Date(timestamp * 1000).toLocaleString(undefined, { hour12: false });
}
