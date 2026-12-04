// SPDX-License-Identifier: AGPL-3.0-or-later

// Package docker is a minimal, read-only Docker Engine API client.
//
// It only ever sends GET requests, and is meant to talk to a socket proxy
// that allows nothing else. There is deliberately no way to send any other
// method from this package.
package docker

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type Client struct {
	base string
	http *http.Client
}

// New accepts "tcp://host:port", "http://host:port" or "unix:///path/to.sock".
func New(host string) (*Client, error) {
	u, err := url.Parse(host)
	if err != nil {
		return nil, fmt.Errorf("bad docker host %q: %w", host, err)
	}
	transport := &http.Transport{Proxy: nil, MaxIdleConns: 2, IdleConnTimeout: 90 * time.Second}
	base := ""
	switch u.Scheme {
	case "tcp", "http":
		if u.Host == "" {
			return nil, fmt.Errorf("bad docker host %q", host)
		}
		base = "http://" + u.Host
	case "unix":
		path := u.Path
		transport.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, "unix", path)
		}
		base = "http://docker"
	default:
		return nil, fmt.Errorf("docker host %q must start with tcp://, http:// or unix://", host)
	}
	return &Client{base: base, http: &http.Client{Transport: transport, Timeout: 15 * time.Second}}, nil
}

func (c *Client) get(ctx context.Context, path string, out any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.base+path, nil)
	if err != nil {
		return err
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	body := io.LimitReader(resp.Body, 32<<20)
	if resp.StatusCode != http.StatusOK {
		msg, _ := io.ReadAll(io.LimitReader(body, 512))
		return fmt.Errorf("docker API %s: %s %s", path, resp.Status, strings.TrimSpace(string(msg)))
	}
	return json.NewDecoder(body).Decode(out)
}

type Version struct {
	Version    string `json:"Version"`
	APIVersion string `json:"ApiVersion"`
}

func (c *Client) Version(ctx context.Context) (Version, error) {
	var v Version
	err := c.get(ctx, "/version", &v)
	return v, err
}

type Port struct {
	IP          string `json:"IP"`
	PrivatePort int    `json:"PrivatePort"`
	PublicPort  int    `json:"PublicPort"`
	Type        string `json:"Type"`
}

type Container struct {
	ID      string            `json:"Id"`
	Names   []string          `json:"Names"`
	Image   string            `json:"Image"`
	ImageID string            `json:"ImageID"`
	State   string            `json:"State"`
	Status  string            `json:"Status"`
	Created int64             `json:"Created"`
	Ports   []Port            `json:"Ports"`
	Labels  map[string]string `json:"Labels"`
}

// Containers lists all containers, running or not.
func (c *Client) Containers(ctx context.Context) ([]Container, error) {
	var out []Container
	err := c.get(ctx, "/containers/json?all=1", &out)
	return out, err
}

// Mount is one of a container's mounts, from its inspect data.
type Mount struct {
	Type        string `json:"Type"`
	Source      string `json:"Source"`
	Destination string `json:"Destination"`
	RW          bool   `json:"RW"`
}

// Inspect holds only the parts of a container's inspect data that the
// security checks use. Everything else, notably the environment (which
// often holds passwords), is never decoded.
type Inspect struct {
	Config struct {
		User string `json:"User"`
	} `json:"Config"`
	HostConfig struct {
		Privileged     bool     `json:"Privileged"`
		ReadonlyRootfs bool     `json:"ReadonlyRootfs"`
		NetworkMode    string   `json:"NetworkMode"`
		PidMode        string   `json:"PidMode"`
		IpcMode        string   `json:"IpcMode"`
		CapAdd         []string `json:"CapAdd"`
		SecurityOpt    []string `json:"SecurityOpt"`
		Memory         int64    `json:"Memory"`
		NanoCpus       int64    `json:"NanoCpus"`
		CpuQuota       int64    `json:"CpuQuota"`
		PidsLimit      *int64   `json:"PidsLimit"`
		Devices        []any    `json:"Devices"`
	} `json:"HostConfig"`
	Mounts []Mount `json:"Mounts"`
}

// InspectContainer reads one container's configuration (GET only).
func (c *Client) InspectContainer(ctx context.Context, id string) (Inspect, error) {
	var out Inspect
	err := c.get(ctx, "/containers/"+url.PathEscape(id)+"/json", &out)
	return out, err
}

// Stats holds the parts of a container's resource statistics Ops reads:
// counters only, from which the agent works out rates between its own
// samples.
type Stats struct {
	CPUStats struct {
		CPUUsage struct {
			TotalUsage uint64 `json:"total_usage"`
		} `json:"cpu_usage"`
		SystemUsage uint64 `json:"system_cpu_usage"`
		OnlineCPUs  int    `json:"online_cpus"`
	} `json:"cpu_stats"`
	MemoryStats struct {
		Usage uint64            `json:"usage"`
		Limit uint64            `json:"limit"`
		Stats map[string]uint64 `json:"stats"`
	} `json:"memory_stats"`
	Networks map[string]struct {
		RxBytes uint64 `json:"rx_bytes"`
		TxBytes uint64 `json:"tx_bytes"`
	} `json:"networks"`
}

// ContainerStats reads one sample of a running container's statistics
// (GET only; one-shot, so the daemon doesn't wait for a second sample).
func (c *Client) ContainerStats(ctx context.Context, id string) (Stats, error) {
	var out Stats
	err := c.get(ctx, "/containers/"+url.PathEscape(id)+"/stats?stream=false&one-shot=true", &out)
	return out, err
}
