// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

// fakeHost builds a /proc and /sys tree like a small arm64 board's, seen
// from a container with the host's / mounted at /host.
func fakeHost(t *testing.T) (*Host, string) {
	dir := t.TempDir()
	proc, sys := filepath.Join(dir, "proc"), filepath.Join(dir, "sys")
	write(t, filepath.Join(proc, "stat"), "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
	write(t, filepath.Join(proc, "meminfo"), "MemTotal:        4000000 kB\nMemFree:          500000 kB\nMemAvailable:    3000000 kB\n")
	write(t, filepath.Join(proc, "loadavg"), "0.567 0.40 0.30 1/200 1234\n")
	write(t, filepath.Join(proc, "self/mountinfo"), strings.Join([]string{
		`600 500 0:52 / / rw,relatime - overlay overlay rw`,
		`601 600 0:53 / /proc rw - proc proc rw`,
		`610 600 179:2 / /host ro,relatime - ext4 /dev/mmcblk0p2 rw`,
		`611 610 8:17 / /host/srv/dev-disk-by-uuid-1 ro - ext4 /dev/sdb1 rw`,
		`612 610 8:33 / /host/srv/My\040Disk ro - btrfs /dev/sdc1 rw`,
		`613 610 179:2 /etc/hostname /host/etc/hostname ro - ext4 /dev/mmcblk0p2 rw`,
		`614 610 0:60 / /host/run ro - tmpfs tmpfs rw`,
		`615 610 179:2 /var/lib/docker /host/var/lib/docker ro - ext4 /dev/mmcblk0p2 rw`,
		`616 600 179:2 /etc/resolv.conf /etc/resolv.conf rw - ext4 /dev/mmcblk0p2 rw`,
	}, "\n"))
	write(t, filepath.Join(sys, "class/hwmon/hwmon0/name"), "cpu_thermal\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon0/temp1_input"), "48312\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon1/name"), "nvme\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon1/temp1_input"), "38850\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon1/temp1_label"), "Composite\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon1/temp1_crit"), "84850\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon1/temp2_input"), "-273150\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon2/name"), "pwmfan\n")
	write(t, filepath.Join(sys, "class/hwmon/hwmon2/fan1_input"), "1450\n")
	h := &Host{
		Proc: proc, Sys: sys, Root: "/host", Wait: time.Millisecond,
		IsDir: func(p string) bool { return !strings.Contains(p, "/etc/") },
		Statfs: func(p string) (uint64, uint64, uint64, error) {
			switch p {
			case "/host":
				return 100, 60, 50, nil
			case "/host/srv/dev-disk-by-uuid-1":
				return 2000, 1500, 1500, nil
			case "/host/srv/My Disk":
				return 1000, 1000, 1000, nil
			}
			return 0, 0, 0, errors.New("not here")
		},
	}
	return h, proc
}

func TestHostMetrics(t *testing.T) {
	h, proc := fakeHost(t)
	var m Metrics
	// First reading: both samples equal, so 0 %.
	if err := h.Collect(context.Background(), &m); err != nil {
		t.Fatal(err)
	}
	if m.CPU == nil || *m.CPU != 0 {
		t.Fatalf("first cpu %v", m.CPU)
	}
	if m.MemTotal != 4096000000 || m.MemUsed != 1024000000 || *m.MemPercent != 25 || *m.Load1 != 0.57 {
		t.Fatalf("mem/load %+v", m)
	}
	if len(m.Disks) != 3 || m.Disks[0].Mount != "/" || m.Disks[1].Mount != "/srv/My Disk" || m.Disks[2].Mount != "/srv/dev-disk-by-uuid-1" {
		t.Fatalf("disks %+v", m.Disks)
	}
	if d := m.Disks[0]; d.Used != 40 || d.Percent != 44.4 || d.Device != "/dev/mmcblk0p2" || d.FSType != "ext4" {
		t.Fatalf("root disk %+v", d)
	}
	if len(m.Temps) != 2 || m.Temps[0].Label != "cpu_thermal 0" || m.Temps[0].Value != 48.3 ||
		m.Temps[1].Label != "Composite" || m.Temps[1].Max != 84.9 {
		t.Fatalf("temps %+v", m.Temps)
	}
	if len(m.Fans) != 1 || m.Fans[0].Label != "pwmfan fan1" || m.Fans[0].Value != 1450 {
		t.Fatalf("fans %+v", m.Fans)
	}

	// Second reading: 100 more busy jiffies out of 400.
	write(t, filepath.Join(proc, "stat"), "cpu  150 0 150 1100 0 0 0 0 0 0\n")
	var m2 Metrics
	if err := h.Collect(context.Background(), &m2); err != nil {
		t.Fatal(err)
	}
	if *m2.CPU != 25 {
		t.Fatalf("cpu %v", *m2.CPU)
	}
}

func TestHostNativeAndThermalZones(t *testing.T) {
	dir := t.TempDir()
	proc, sys := filepath.Join(dir, "proc"), filepath.Join(dir, "sys")
	write(t, filepath.Join(proc, "stat"), "cpu  1 0 1 8 0 0 0 0\n")
	write(t, filepath.Join(proc, "self/mountinfo"), "22 1 259:2 / / rw - ext4 /dev/nvme0n1p2 rw\n23 22 0:5 / /tmp rw - tmpfs tmpfs rw\n")
	write(t, filepath.Join(sys, "class/thermal/thermal_zone0/type"), "x86_pkg_temp\n")
	write(t, filepath.Join(sys, "class/thermal/thermal_zone0/temp"), "52000\n")
	h := &Host{Proc: proc, Sys: sys, Root: "/", Wait: time.Millisecond,
		IsDir:  func(string) bool { return true },
		Statfs: func(string) (uint64, uint64, uint64, error) { return 10, 5, 5, nil }}
	var m Metrics
	if err := h.Collect(context.Background(), &m); err != nil {
		t.Fatal(err)
	}
	if len(m.Disks) != 1 || m.Disks[0].Mount != "/" || m.MemPercent != nil {
		t.Fatalf("%+v", m)
	}
	if len(m.Temps) != 1 || m.Temps[0].Label != "x86_pkg_temp" || m.Temps[0].Value != 52 {
		t.Fatalf("temps %+v", m.Temps)
	}
}

func TestHostWithoutProcFails(t *testing.T) {
	h := &Host{Proc: t.TempDir(), Wait: time.Millisecond}
	if err := h.Collect(context.Background(), &Metrics{}); err == nil {
		t.Fatal("want an error without /proc/stat")
	}
}

func TestUnescape(t *testing.T) {
	if got := unescape(`/srv/My\040Disk\134x`); got != `/srv/My Disk\x` {
		t.Fatalf("%q", got)
	}
	if got := unescape(`/a\04`); got != `/a\04` {
		t.Fatalf("%q", got)
	}
}

func TestFallback(t *testing.T) {
	h, _ := fakeHost(t)
	down := &Glances{BaseURL: "http://127.0.0.1:1"}
	c := &Collector{Adapters: []Adapter{&Fallback{Primary: down, Backup: h}}}
	m := c.Collect(context.Background())
	if len(m.Errors) != 0 || len(m.Sources) != 1 || m.Sources[0] != "host" || m.CPU == nil {
		t.Fatalf("%+v", m)
	}

	srv := fakeGlances("4", sensorsJSON)
	defer srv.Close()
	c = &Collector{Adapters: []Adapter{&Fallback{Primary: &Glances{BaseURL: srv.URL}, Backup: h}}}
	m = c.Collect(context.Background())
	if len(m.Sources) != 1 || m.Sources[0] != "glances" || *m.CPU != 12.3 {
		t.Fatalf("%+v", m)
	}

	broken := &Host{Proc: t.TempDir(), Wait: time.Millisecond}
	c = &Collector{Adapters: []Adapter{&Fallback{Primary: down, Backup: broken}}}
	m = c.Collect(context.Background())
	if len(m.Errors) != 1 || !strings.Contains(m.Errors[0], "host:") || len(m.Sources) != 0 {
		t.Fatalf("%+v", m)
	}
}
