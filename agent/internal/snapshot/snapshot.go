// SPDX-License-Identifier: AGPL-3.0-or-later

// Package snapshot gathers what the agent reports to the hub.
//
// Only an allowlist of container labels is reported. Environment variables,
// mounts and commands are never collected, because they often hold secrets.
package snapshot

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"sort"
	"strings"
	"time"

	"ops/agent/internal/docker"
	"ops/agent/internal/host"
)

var allowedLabels = map[string]bool{
	"com.docker.compose.project":       true,
	"com.docker.compose.service":       true,
	"org.opencontainers.image.source":  true,
	"org.opencontainers.image.version": true,
	"org.opencontainers.image.title":   true,
}

// FilterLabels keeps only labels Ops uses: the allowlist above and "ops.*".
func FilterLabels(in map[string]string) map[string]string {
	out := map[string]string{}
	for k, v := range in {
		if allowedLabels[k] || strings.HasPrefix(k, "ops.") {
			out[k] = v
		}
	}
	return out
}

type Port struct {
	IP      string `json:"ip"`
	Private int    `json:"private"`
	Public  int    `json:"public,omitempty"`
	Type    string `json:"type"`
}

type Container struct {
	ID      string            `json:"id"`
	Name    string            `json:"name"`
	Image   string            `json:"image"`
	ImageID string            `json:"image_id"`
	State   string            `json:"state"`
	Status  string            `json:"status"`
	Created int64             `json:"created"`
	Ports   []Port            `json:"ports"`
	Labels  map[string]string `json:"labels"`
}

type Docker struct {
	Available bool   `json:"available"`
	Version   string `json:"version"`
	Error     string `json:"error,omitempty"`
}

type Snapshot struct {
	Type        string      `json:"type"`
	CollectedAt float64     `json:"collected_at"`
	Host        host.Info   `json:"host"`
	Docker      Docker      `json:"docker"`
	Containers  []Container `json:"containers"`
}

// DockerAPI is the part of the Docker client the collector needs.
type DockerAPI interface {
	Version(ctx context.Context) (docker.Version, error)
	Containers(ctx context.Context) ([]docker.Container, error)
}

type Collector struct {
	Docker   DockerAPI // nil when Docker collection is off
	HostRoot string
	ProcRoot string
	Now      func() time.Time
}

func (c *Collector) Collect(ctx context.Context) Snapshot {
	now := time.Now
	if c.Now != nil {
		now = c.Now
	}
	proc := c.ProcRoot
	if proc == "" {
		proc = "/proc"
	}
	s := Snapshot{
		Type:        "snapshot",
		CollectedAt: float64(now().UnixMilli()) / 1000,
		Host:        host.Read(c.HostRoot, proc),
		Containers:  []Container{},
	}
	if c.Docker == nil {
		return s
	}
	v, err := c.Docker.Version(ctx)
	if err != nil {
		s.Docker.Error = truncate(err.Error(), 250)
		return s
	}
	list, err := c.Docker.Containers(ctx)
	if err != nil {
		s.Docker.Error = truncate(err.Error(), 250)
		return s
	}
	s.Docker = Docker{Available: true, Version: v.Version}
	for _, dc := range list {
		name := dc.ID
		if len(dc.Names) > 0 {
			name = strings.TrimPrefix(dc.Names[0], "/")
		}
		id := dc.ID
		if len(id) > 12 {
			id = id[:12]
		}
		ct := Container{
			ID: id, Name: name, Image: dc.Image, ImageID: dc.ImageID,
			State: dc.State, Status: dc.Status, Created: dc.Created,
			Ports: []Port{}, Labels: FilterLabels(dc.Labels),
		}
		seen := map[Port]bool{}
		for _, p := range dc.Ports {
			port := Port{IP: p.IP, Private: p.PrivatePort, Public: p.PublicPort, Type: p.Type}
			// Docker lists IPv4 and IPv6 bindings separately; keep one.
			key := Port{Private: port.Private, Public: port.Public, Type: port.Type}
			if seen[key] {
				continue
			}
			seen[key] = true
			ct.Ports = append(ct.Ports, port)
		}
		sort.Slice(ct.Ports, func(i, j int) bool {
			a, b := ct.Ports[i], ct.Ports[j]
			if a.Private != b.Private {
				return a.Private < b.Private
			}
			return a.Type < b.Type
		})
		s.Containers = append(s.Containers, ct)
	}
	sort.Slice(s.Containers, func(i, j int) bool { return s.Containers[i].Name < s.Containers[j].Name })
	return s
}

// Fingerprint identifies the parts of a snapshot that matter for change
// detection, ignoring timestamps and uptime.
func Fingerprint(s Snapshot) string {
	s.CollectedAt = 0
	s.Host.Uptime = 0
	b, _ := json.Marshal(s)
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}
