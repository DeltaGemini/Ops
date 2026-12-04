// SPDX-License-Identifier: AGPL-3.0-or-later
// Readable names for disks, temperature sensors and fans. The owner can name
// each one in Chart settings; otherwise disks get a shorter default.

import type { Disk, NodePrefs } from "./types";

export type NameKind = "disk" | "temp" | "fan";

export const nameKey = (kind: NameKind, id: string) => `${kind}:${id}`;

/** The name to show for a disk: the owner's, else the label in a
 * "by-label" mount point, else the device for a "by-uuid" one (a long
 * string of hex is no use as a name), else the mount point itself. */
export function diskName(d: Disk, prefs?: NodePrefs | null): string {
  const named = prefs?.names?.[nameKey("disk", d.mount)];
  if (named) return named;
  return defaultDiskName(d);
}

export function defaultDiskName(d: Pick<Disk, "mount" | "device">): string {
  const last = d.mount.split("/").filter(Boolean).pop() ?? d.mount;
  const byLabel = last.match(/by-label-(.+)$/);
  if (byLabel) return decodeLabel(byLabel[1]);
  if (/by-(uuid|id|partuuid)-/.test(last)) {
    const dev = d.device.split("/").filter(Boolean).pop();
    if (dev) return dev;
  }
  return d.mount;
}

/** Mount helpers escape characters such as spaces in labels ("\x20"). */
function decodeLabel(s: string): string {
  return s.replace(/\\x([0-9a-fA-F]{2})/g, (_, h: string) => String.fromCharCode(parseInt(h, 16)));
}

/** The name to show for a temperature sensor or fan. */
export function sensorName(kind: "temp" | "fan", label: string, prefs?: NodePrefs | null): string {
  return prefs?.names?.[nameKey(kind, label)] || label;
}
