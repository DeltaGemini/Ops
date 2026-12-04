// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { defaultDiskName, diskName, sensorName } from "./names";

const disk = (mount: string, device = "/dev/sdb1") => ({ mount, device, fs_type: "ext4", total: 1, used: 0, percent: 0 });

describe("disk names", () => {
  it("uses the label from a by-label mount point", () => {
    expect(defaultDiskName(disk("/srv/dev-disk-by-label-Media"))).toBe("Media");
    expect(defaultDiskName(disk("/srv/dev-disk-by-label-Big\\x20Disk"))).toBe("Big Disk");
  });
  it("uses the device for a by-uuid mount point", () => {
    expect(defaultDiskName(disk("/srv/dev-disk-by-uuid-0f3c2b1a-1111-2222-3333-444455556666"))).toBe("sdb1");
  });
  it("keeps ordinary mount points", () => {
    expect(defaultDiskName(disk("/"))).toBe("/");
    expect(defaultDiskName(disk("/mnt/backup"))).toBe("/mnt/backup");
  });
  it("prefers the owner's name", () => {
    expect(diskName(disk("/mnt/backup"), { names: { "disk:/mnt/backup": "Backups" } })).toBe("Backups");
    expect(sensorName("fan", "fan1", { names: { "fan:fan1": "Case" } })).toBe("Case");
    expect(sensorName("temp", "cpu_thermal", {})).toBe("cpu_thermal");
  });
});
