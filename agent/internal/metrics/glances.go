// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"context"
	"errors"
	"sort"
	"strings"
	"sync"
)

// Glances reads CPU, memory, load, disks and sensors from a Glances web
// server's REST API (version 4, falling back to version 3).
type Glances struct {
	BaseURL string // for example http://127.0.0.1:61208

	mu      sync.Mutex
	version string // "4" or "3" once detected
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
	for _, candidate := range []string{"4", "3"} {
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

	var fs []glancesFS
	if err := g.fetch(ctx, "fs", &fs); err == nil {
		m.Disks = append(m.Disks, filterDisks(fs)...)
	}

	var sensors []glancesSensor
	if err := g.fetch(ctx, "sensors", &sensors); err == nil {
		temps, fans := splitSensors(sensors)
		m.Temps = append(m.Temps, temps...)
		m.Fans = append(m.Fans, fans...)
	}
	return nil
}

func filterDisks(in []glancesFS) []Disk {
	seen := map[string]bool{}
	var out []Disk
	for _, f := range in {
		if skipFS[f.FSType] || f.Size <= 0 || f.Mount == "" {
			continue
		}
		skip := false
		for _, p := range skipMountPrefixes {
			if f.Mount == p || strings.HasPrefix(f.Mount, p+"/") {
				skip = true
			}
		}
		// Bind mounts show the same device more than once; keep the first.
		if skip || seen[f.Device] {
			continue
		}
		seen[f.Device] = true
		out = append(out, Disk{
			Mount: f.Mount, Device: f.Device, FSType: f.FSType,
			Total: uint64(f.Size), Used: uint64(f.Used), Percent: round(f.Percent, 1),
		})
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
