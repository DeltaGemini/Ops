// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"sort"
	"strings"
	"sync"
)

// Glances reads CPU, memory, load, disks and sensors from a Glances web
// server's REST API (version 5, falling back to versions 4 and 3).
type Glances struct {
	BaseURL string // for example http://127.0.0.1:61208

	mu      sync.Mutex
	version string // "5", "4" or "3" once detected
}

// API versions to try, newest first.
var glancesVersions = []string{"5", "4", "3"}

// glancesList reads a plugin that lists things (fs, sensors): a bare JSON
// list up to API version 4, an object with the list under "data" from
// version 5.
type glancesList[T any] []T

func (l *glancesList[T]) UnmarshalJSON(b []byte) error {
	b = bytes.TrimSpace(b)
	if len(b) > 0 && b[0] == '{' {
		var wrapped struct {
			Data []T `json:"data"`
		}
		if err := json.Unmarshal(b, &wrapped); err != nil {
			return err
		}
		*l = wrapped.Data
		return nil
	}
	var bare []T
	if err := json.Unmarshal(b, &bare); err != nil {
		return err
	}
	*l = bare
	return nil
}

func (g *Glances) Name() string { return "glances" }

// Pseudo and container filesystems that say nothing about real disks.
var skipFS = map[string]bool{
	"overlay": true, "tmpfs": true, "devtmpfs": true, "squashfs": true,
	"proc": true, "sysfs": true, "cgroup": true, "cgroup2": true, "nsfs": true,
	"autofs": true, "fuse.lxcfs": true, "ramfs": true, "efivarfs": true,
}

var skipMountPrefixes = []string{"/var/lib/docker", "/run", "/snap", "/sys", "/proc", "/dev"}

type glancesSensor struct {
	Label    string   `json:"label"`
	Value    *float64 `json:"value"`
	Unit     string   `json:"unit"`
	Type     string   `json:"type"`
	Critical *float64 `json:"critical"`
}

type glancesFS struct {
	Device  string  `json:"device_name"`
	FSType  string  `json:"fs_type"`
	Mount   string  `json:"mnt_point"`
	Size    float64 `json:"size"`
	Used    float64 `json:"used"`
	Percent float64 `json:"percent"`
}

func (g *Glances) url(version, plugin string) string {
	return strings.TrimRight(g.BaseURL, "/") + "/api/" + version + "/" + plugin
}

// fetch reads one plugin, detecting the API version on first use.
func (g *Glances) fetch(ctx context.Context, plugin string, v any) error {
	g.mu.Lock()
	version := g.version
	g.mu.Unlock()
	if version != "" {
		return getJSON(ctx, g.url(version, plugin), v)
	}
	var lastErr error
	for _, candidate := range glancesVersions {
		err := getJSON(ctx, g.url(candidate, plugin), v)
		if err == nil {
			g.mu.Lock()
			g.version = candidate
			g.mu.Unlock()
			return nil
		}
		lastErr = err
		var se *statusError
		if !errors.As(err, &se) || se.code != 404 {
			return err // not a version mismatch: Glances is down or broken
		}
	}
	return lastErr
}

func (g *Glances) Collect(ctx context.Context, m *Metrics) error {
	var cpu struct {
		Total *float64 `json:"total"`
	}
	if err := g.fetch(ctx, "cpu", &cpu); err != nil {
		return err
	}
	if cpu.Total != nil && finite(*cpu.Total) {
		m.CPU = ptr(round(*cpu.Total, 1))
	}

	var mem struct {
		Total   float64  `json:"total"`
		Used    float64  `json:"used"`
		Percent *float64 `json:"percent"`
	}
	if err := g.fetch(ctx, "mem", &mem); err == nil {
		m.MemTotal, m.MemUsed = uint64(mem.Total), uint64(mem.Used)
		if mem.Percent != nil && finite(*mem.Percent) {
			m.MemPercent = ptr(round(*mem.Percent, 1))
		}
	}

	var load struct {
		Min1 *float64 `json:"min1"`
	}
	if err := g.fetch(ctx, "load", &load); err == nil && load.Min1 != nil && finite(*load.Min1) {
		m.Load1 = ptr(round(*load.Min1, 2))
	}

	var fs glancesList[glancesFS]
	if err := g.fetch(ctx, "fs", &fs); err == nil {
		m.Disks = append(m.Disks, filterDisks(fs)...)
	}

	var sensors glancesList[glancesSensor]
	if err := g.fetch(ctx, "sensors", &sensors); err == nil {
		temps, fans := splitSensors(sensors)
		m.Temps = append(m.Temps, temps...)
		m.Fans = append(m.Fans, fans...)
	}
	return nil
}

// When Glances runs in a container, the host's root filesystem is usually
// mounted at one of these paths, so host mounts appear under it.
var hostRootPrefixes = []string{"/rootfs", "/hostfs", "/host", "/mnt/root"}

// Files Docker bind-mounts into every container. They show the filesystem
// that holds Docker's data, not a mount the owner made.
var dockerFileMounts = map[string]bool{
	"/etc/hostname": true, "/etc/hosts": true, "/etc/resolv.conf": true,
}

// hostMount turns a mount point seen inside a Glances container back into
// the host's path: "/mnt/root/srv/data" → "/srv/data", "/mnt/root" → "/".
func hostMount(mount string) string {
	for _, p := range hostRootPrefixes {
		if mount == p {
			return "/"
		}
		if strings.HasPrefix(mount, p+"/") {
			return strings.TrimPrefix(mount, p)
		}
	}
	return mount
}

// better reports whether mount a is a clearer name than b for one device:
// a real mount beats a Docker file mount, then the shorter path wins.
func better(a, b string) bool {
	if dockerFileMounts[a] != dockerFileMounts[b] {
		return dockerFileMounts[b]
	}
	if len(a) != len(b) {
		return len(a) < len(b)
	}
	return a < b
}

func filterDisks(in []glancesFS) []Disk {
	byDevice := map[string]int{}
	var out []Disk
	for _, f := range in {
		if skipFS[f.FSType] || f.Size <= 0 || f.Mount == "" {
			continue
		}
		mount := hostMount(f.Mount)
		skip := false
		for _, p := range skipMountPrefixes {
			if mount == p || strings.HasPrefix(mount, p+"/") {
				skip = true
			}
		}
		if skip {
			continue
		}
		d := Disk{
			Mount: mount, Device: f.Device, FSType: f.FSType,
			Total: uint64(f.Size), Used: uint64(f.Used), Percent: round(f.Percent, 1),
		}
		// Bind mounts show one device more than once; keep the clearest name.
		if i, ok := byDevice[f.Device]; ok {
			if better(mount, out[i].Mount) {
				out[i] = d
			}
			continue
		}
		byDevice[f.Device] = len(out)
		out = append(out, d)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Mount < out[j].Mount })
	return out
}

func splitSensors(in []glancesSensor) (temps, fans []Reading) {
	for _, s := range in {
		if s.Value == nil || !finite(*s.Value) {
			continue
		}
		v := *s.Value
		switch {
		case strings.HasPrefix(s.Type, "temperature"):
			critical := 0.0
			if s.Critical != nil && finite(*s.Critical) && *s.Critical > 0 {
				critical = *s.Critical
			}
			if strings.EqualFold(s.Unit, "F") { // Ops is metric throughout
				v = (v - 32) * 5 / 9
				if critical > 0 {
					critical = (critical - 32) * 5 / 9
				}
			}
			if v <= -50 || v >= 200 { // unplugged probes report nonsense
				continue
			}
			temps = append(temps, Reading{Label: s.Label, Value: round(v, 1), Unit: "C", Max: round(critical, 1)})
		case s.Type == "fan_speed":
			fans = append(fans, Reading{Label: s.Label, Value: round(v, 0), Unit: "rpm"})
		}
	}
	return temps, fans
}
