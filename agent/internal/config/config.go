// SPDX-License-Identifier: AGPL-3.0-or-later

// Package config reads the agent's settings from environment variables.
// The agent key is read from a file, never from a variable.
package config

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Hub is one hub the agent may connect to, with the SHA-256 fingerprint of
// its agent-endpoint certificate.
type Hub struct {
	URL         string
	Fingerprint string // "sha256:<hex>", empty only for insecure ws:// hubs
}

type Config struct {
	NodeName   string
	Hubs       []Hub
	Key        string
	DockerHost string // "" disables Docker collection
	Address    string // address the hub uses for links to this node's containers
	HostRoot   string // where host files are mounted (/etc for os-release and hostname, folders for disks)
	// HostMetrics: "auto" reads the host directly when Glances doesn't
	// answer, "on" always reads the host (Glances unused), "off" never.
	HostMetrics  string
	Interval     time.Duration
	AllowPlainWS bool

	GlancesURL      string // "" when off
	MetricSources   string // raw OPS_METRIC_SOURCES JSON, parsed by the metrics package
	MetricsInterval time.Duration

	// ExecutorSocket is the local executor's Unix socket; "" when this node
	// has no executor. The agent only carries signed commands to it.
	ExecutorSocket string

	// HostReport: "on" reads failed logins, updates and the firewall
	// natively (an agent running directly on the host), "off" doesn't,
	// "auto" (the default) means on unless the agent runs in a container.
	HostReport string

	// ContainerLogs lets a hub read the tail of a container's log on
	// request (OPS_CONTAINER_LOGS=on). Off by default: logs can hold
	// secrets.
	ContainerLogs bool
}

var fingerprintRE = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)

func split(v string) []string {
	var out []string
	for _, p := range strings.Split(v, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}

// Load reads the configuration using getenv (os.Getenv in production).
func Load(getenv func(string) string) (*Config, error) {
	c := &Config{
		NodeName:     strings.TrimSpace(getenv("OPS_NODE_NAME")),
		Address:      strings.TrimSpace(getenv("OPS_NODE_ADDRESS")),
		HostRoot:     strings.TrimSpace(getenv("OPS_HOST_ROOT")),
		DockerHost:   strings.TrimSpace(getenv("OPS_DOCKER_HOST")),
		Interval:     10 * time.Second,
		AllowPlainWS: getenv("OPS_ALLOW_PLAIN_WS") == "1",
	}
	c.GlancesURL = strings.TrimSpace(getenv("OPS_GLANCES_URL"))
	if c.GlancesURL == "" {
		c.GlancesURL = "http://127.0.0.1:61208"
	}
	if strings.EqualFold(c.GlancesURL, "off") {
		c.GlancesURL = ""
	} else if u, err := url.Parse(c.GlancesURL); err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return nil, fmt.Errorf("OPS_GLANCES_URL must be an http:// or https:// address, or off; got %q", c.GlancesURL)
	}
	c.HostMetrics = strings.ToLower(strings.TrimSpace(getenv("OPS_HOST_METRICS")))
	if c.HostMetrics == "" {
		c.HostMetrics = "auto"
	}
	if c.HostMetrics != "auto" && c.HostMetrics != "on" && c.HostMetrics != "off" {
		return nil, fmt.Errorf("OPS_HOST_METRICS must be auto, on or off; got %q", c.HostMetrics)
	}
	c.MetricSources = getenv("OPS_METRIC_SOURCES")
	c.MetricsInterval = 30 * time.Second
	if v := strings.TrimSpace(getenv("OPS_METRICS_INTERVAL")); v != "" {
		secs, err := strconv.Atoi(v)
		if err != nil || secs < 10 || secs > 60 {
			return nil, fmt.Errorf("OPS_METRICS_INTERVAL must be whole seconds between 10 and 60, got %q", v)
		}
		c.MetricsInterval = time.Duration(secs) * time.Second
	}
	c.HostReport = strings.ToLower(strings.TrimSpace(getenv("OPS_HOST_REPORT")))
	if c.HostReport == "" {
		c.HostReport = "auto"
	}
	if c.HostReport != "auto" && c.HostReport != "on" && c.HostReport != "off" {
		return nil, fmt.Errorf("OPS_HOST_REPORT must be auto, on or off; got %q", c.HostReport)
	}
	switch v := strings.ToLower(strings.TrimSpace(getenv("OPS_CONTAINER_LOGS"))); v {
	case "", "off":
	case "on":
		c.ContainerLogs = true
	default:
		return nil, fmt.Errorf("OPS_CONTAINER_LOGS must be on or off; got %q", v)
	}
	c.ExecutorSocket = strings.TrimSpace(getenv("OPS_EXECUTOR_SOCKET"))
	if strings.EqualFold(c.ExecutorSocket, "off") {
		c.ExecutorSocket = ""
	}
	if c.ExecutorSocket != "" && !strings.HasPrefix(c.ExecutorSocket, "/") {
		return nil, fmt.Errorf("OPS_EXECUTOR_SOCKET must be an absolute path, or off; got %q", c.ExecutorSocket)
	}
	if c.HostRoot == "" {
		c.HostRoot = "/"
	}
	if c.DockerHost == "" {
		c.DockerHost = "tcp://127.0.0.1:2375"
	}
	if strings.EqualFold(c.DockerHost, "off") {
		c.DockerHost = ""
	}
	if v := strings.TrimSpace(getenv("OPS_POLL_INTERVAL")); v != "" {
		secs, err := strconv.Atoi(v)
		if err != nil || secs < 2 || secs > 3600 {
			return nil, fmt.Errorf("OPS_POLL_INTERVAL must be whole seconds between 2 and 3600, got %q", v)
		}
		c.Interval = time.Duration(secs) * time.Second
	}

	urls := split(getenv("OPS_HUB_URLS"))
	fps := split(strings.ToLower(getenv("OPS_HUB_FINGERPRINTS")))
	if len(urls) == 0 {
		return nil, errors.New("OPS_HUB_URLS is required (comma-separated; the agent reports to every hub listed)")
	}
	for i, raw := range urls {
		u, err := url.Parse(raw)
		if err != nil || u.Host == "" {
			return nil, fmt.Errorf("bad hub URL %q", raw)
		}
		h := Hub{URL: strings.TrimRight(raw, "/")}
		switch u.Scheme {
		case "wss":
			if i >= len(fps) || !fingerprintRE.MatchString(fps[i]) {
				return nil, fmt.Errorf("hub %s needs a fingerprint in OPS_HUB_FINGERPRINTS (sha256:<64 hex>), in the same order as OPS_HUB_URLS", raw)
			}
			h.Fingerprint = fps[i]
		case "ws":
			if !c.AllowPlainWS {
				return nil, fmt.Errorf("hub %s uses unencrypted ws://; use wss:// or set OPS_ALLOW_PLAIN_WS=1 for testing", raw)
			}
		default:
			return nil, fmt.Errorf("hub URL %q must start with wss://", raw)
		}
		c.Hubs = append(c.Hubs, h)
	}

	keyFile := strings.TrimSpace(getenv("OPS_AGENT_KEY_FILE"))
	if keyFile == "" {
		return nil, errors.New("OPS_AGENT_KEY_FILE is required")
	}
	data, err := os.ReadFile(keyFile)
	if err != nil {
		return nil, fmt.Errorf("reading OPS_AGENT_KEY_FILE: %w", err)
	}
	c.Key = strings.TrimSpace(string(data))
	if c.Key == "" {
		return nil, errors.New("the agent key file is empty")
	}
	return c, nil
}
