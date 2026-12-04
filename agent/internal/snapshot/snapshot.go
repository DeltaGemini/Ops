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
	"net"
	"sort"
	"strings"
	"time"

	"ops/agent/internal/docker"
	"ops/agent/internal/host"
	"ops/agent/internal/listen"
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
	// Config is what the hub's security checks look at; nil until it has
	// been read (or when it couldn't be).
	Config *Config `json:"config,omitempty"`
	// Stats is a running container's resource use, when it could be read.
	Stats *Stats `json:"stats,omitempty"`
}

// Mount is a container mount as the hub's checks see it.
type Mount struct {
	Type        string `json:"type"`
	Source      string `json:"source"`
	Destination string `json:"destination"`
	RW          bool   `json:"rw"`
}

// Config is the security-relevant part of a container's configuration.
// It never includes environment variables.
type Config struct {
	Privileged     bool     `json:"privileged"`
	User           string   `json:"user"`
	ReadOnlyRootfs bool     `json:"read_only_rootfs"`
	NetworkMode    string   `json:"network_mode"`
	PidMode        string   `json:"pid_mode"`
	IpcMode        string   `json:"ipc_mode"`
	CapAdd         []string `json:"cap_add"`
	SecurityOpt    []string `json:"security_opt"`
	Memory         int64    `json:"memory"`
	NanoCPUs       int64    `json:"nano_cpus"`
	CPUQuota       int64    `json:"cpu_quota"`
	PidsLimit      int64    `json:"pids_limit"`
	Devices        int      `json:"devices"`
	Mounts         []Mount  `json:"mounts"`
}

const (
	maxMounts = 40
	// Configuration only changes when a container is recreated (a new ID)
	// or with `docker update`, so it is read once and refreshed now and then.
	configMaxAge = 30 * time.Minute
)

type cachedConfig struct {
	cfg *Config
	at  time.Time
}

func toConfig(in docker.Inspect) *Config {
	h := in.HostConfig
	cfg := &Config{
		Privileged: h.Privileged, User: in.Config.User, ReadOnlyRootfs: h.ReadonlyRootfs,
		NetworkMode: h.NetworkMode, PidMode: h.PidMode, IpcMode: h.IpcMode,
		CapAdd: append([]string{}, h.CapAdd...), SecurityOpt: append([]string{}, h.SecurityOpt...),
		Memory: h.Memory, NanoCPUs: h.NanoCpus, CPUQuota: h.CpuQuota, Devices: len(h.Devices),
		Mounts: []Mount{},
	}
	if h.PidsLimit != nil {
		cfg.PidsLimit = *h.PidsLimit
	}
	for _, m := range in.Mounts {
		if len(cfg.Mounts) == maxMounts {
			break
		}
		cfg.Mounts = append(cfg.Mounts, Mount{Type: m.Type, Source: truncate(m.Source, 300),
			Destination: truncate(m.Destination, 300), RW: m.RW})
	}
	sort.Slice(cfg.Mounts, func(i, j int) bool { return cfg.Mounts[i].Destination < cfg.Mounts[j].Destination })
	return cfg
}

// config returns a container's configuration, read through the cache.
func (c *Collector) config(ctx context.Context, id string, now time.Time) *Config {
	insp, ok := c.Docker.(Inspector)
	if !ok {
		return nil
	}
	if c.configs == nil {
		c.configs = map[string]cachedConfig{}
	}
	if e, ok := c.configs[id]; ok && now.Sub(e.at) < configMaxAge {
		return e.cfg
	}
	in, err := insp.InspectContainer(ctx, id)
	if err != nil {
		// Keep what we had; try again next time.
		return c.configs[id].cfg
	}
	cfg := toConfig(in)
	c.configs[id] = cachedConfig{cfg: cfg, at: now}
	return cfg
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
	// Network is what the node listens on and its LAN address.
	Network listen.Network `json:"network"`
}

// DockerAPI is the part of the Docker client the collector needs.
type DockerAPI interface {
	Version(ctx context.Context) (docker.Version, error)
	Containers(ctx context.Context) ([]docker.Container, error)
}

// Inspector is optional: a Docker client that can read a container's
// configuration for the security checks.
type Inspector interface {
	InspectContainer(ctx context.Context, id string) (docker.Inspect, error)
}

type Collector struct {
	Docker   DockerAPI // nil when Docker collection is off
	HostRoot string
	ProcRoot string
	SysRoot  string
	// Addrs returns an interface's addresses; nil skips the LAN address.
	Addrs func(string) ([]net.IP, error)
	Now   func() time.Time

	configs map[string]cachedConfig // full container ID → config
	stats   map[string]statsSample  // full container ID → latest statistics
	statsAt time.Time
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
	sys := c.SysRoot
	if sys == "" {
		sys = "/sys"
	}
	s.Network = listen.Read(proc, sys, c.Addrs)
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
	var running []string
	for _, dc := range list {
		if dc.State == "running" {
			running = append(running, dc.ID)
		}
	}
	stats := c.refreshStats(ctx, running, now())
	live := map[string]bool{}
	defer func() {
		for id := range c.configs {
			if !live[id] {
				delete(c.configs, id)
			}
		}
	}()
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
			Config: c.config(ctx, dc.ID, now()),
			Stats:  stats[dc.ID],
		}
		live[dc.ID] = true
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
// detection, ignoring timestamps, uptime and resource use.
func Fingerprint(s Snapshot) string {
	s.CollectedAt = 0
	s.Host.Uptime = 0
	s.Containers = append([]Container(nil), s.Containers...)
	for i := range s.Containers {
		s.Containers[i].Stats = nil
	}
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
