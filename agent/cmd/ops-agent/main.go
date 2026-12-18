// SPDX-License-Identifier: AGPL-3.0-or-later

// Command ops-agent is the read-only Ops node agent.
//
// It collects host facts and the container list (through a GET-only Docker
// socket proxy) and reports them to the hub over an outbound connection. It
// opens no listening ports and changes nothing on the node.
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"

	"ops/agent/internal/config"
	"ops/agent/internal/docker"
	"ops/agent/internal/hostreport"
	"ops/agent/internal/hubconn"
	"ops/agent/internal/listen"
	"ops/agent/internal/metrics"
	"ops/agent/internal/netstate"
	"ops/agent/internal/ondemand"
	"ops/agent/internal/snapshot"
)

// version is set at build time with -ldflags "-X main.version=…".
var version = "dev"

func main() {
	showVersion := flag.Bool("version", false, "print the version and exit")
	once := flag.Bool("once", false, "collect one snapshot and one set of metrics, print them as JSON and exit (no hub connection)")
	flag.Parse()
	if *showVersion {
		fmt.Println(version)
		return
	}

	logger := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

	if *once {
		os.Exit(runOnce(logger))
	}

	cfg, err := config.Load(os.Getenv)
	if err != nil {
		logger.Error("configuration error", "error", err)
		os.Exit(2)
	}
	collector, err := newCollector(cfg.DockerHost, cfg.HostRoot)
	if err != nil {
		logger.Error("configuration error", "error", err)
		os.Exit(2)
	}

	mc, err := newMetrics(cfg.GlancesURL, cfg.HostMetrics, cfg.HostRoot, cfg.MetricSources)
	if err != nil {
		logger.Error("configuration error", "error", err)
		os.Exit(2)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	logger.Info("ops-agent starting", "version", version, "hubs", len(cfg.Hubs),
		"docker", cfg.DockerHost != "", "metric_adapters", len(mc.Adapters))
	agent := &hubconn.Agent{
		Config: cfg, Source: collector, Metrics: mc, Version: version, Log: logger,
		NetCheck: func() string { return netstate.Check("/proc", "/sys") },
	}
	od := &ondemand.Reader{LogsOn: cfg.ContainerLogs}
	if collector.Docker != nil {
		od.Docker = collector.Docker.(*docker.Client)
	}
	agent.OnDemand = od
	if cfg.ContainerLogs {
		logger.Info("container logs on: a hub may read the last lines of a container's log when someone asks")
	}
	if cfg.HostReport == "on" || (cfg.HostReport == "auto" && !inContainer()) {
		reader := &hostreport.Reader{Run: hostreport.ExecRunner{}, Root: "/", Source: "agent"}
		agent.HostReport = reader.Read
		logger.Info("host report on: failed logins, updates and firewall state every 6 hours")
	}
	agent.Run(ctx)
	logger.Info("ops-agent stopped")
}

func newCollector(dockerHost, hostRoot string) (*snapshot.Collector, error) {
	c := &snapshot.Collector{HostRoot: hostRoot, Addrs: listen.InterfaceAddrs}
	if dockerHost != "" {
		client, err := docker.New(dockerHost)
		if err != nil {
			return nil, err
		}
		c.Docker = client
	}
	return c, nil
}

func newMetrics(glancesURL, hostMetrics, hostRoot, sources string) (*metrics.Collector, error) {
	mc := &metrics.Collector{}
	host := &metrics.Host{Root: hostRoot}
	switch {
	case hostMetrics == "on":
		mc.Adapters = append(mc.Adapters, host)
	case glancesURL != "" && hostMetrics == "auto":
		mc.Adapters = append(mc.Adapters, &metrics.Fallback{Primary: &metrics.Glances{BaseURL: glancesURL}, Backup: host})
	case glancesURL != "":
		mc.Adapters = append(mc.Adapters, &metrics.Glances{BaseURL: glancesURL})
	case hostMetrics == "auto":
		mc.Adapters = append(mc.Adapters, host)
	}
	list, err := metrics.ParseHTTPSources(sources)
	if err != nil {
		return nil, err
	}
	for _, src := range list {
		mc.Adapters = append(mc.Adapters, src)
	}
	return mc, nil
}

// runOnce supports a quick local check of what the agent would report.
func runOnce(logger *slog.Logger) int {
	dockerHost := os.Getenv("OPS_DOCKER_HOST")
	if dockerHost == "" {
		dockerHost = "tcp://127.0.0.1:2375"
	}
	if dockerHost == "off" {
		dockerHost = ""
	}
	root := os.Getenv("OPS_HOST_ROOT")
	if root == "" {
		root = "/"
	}
	c, err := newCollector(dockerHost, root)
	if err != nil {
		logger.Error("configuration error", "error", err)
		return 2
	}
	glances := os.Getenv("OPS_GLANCES_URL")
	if glances == "" {
		glances = "http://127.0.0.1:61208"
	}
	if glances == "off" {
		glances = ""
	}
	hm := strings.ToLower(os.Getenv("OPS_HOST_METRICS"))
	if hm == "" {
		hm = "auto"
	}
	mc, err := newMetrics(glances, hm, root, os.Getenv("OPS_METRIC_SOURCES"))
	if err != nil {
		logger.Error("configuration error", "error", err)
		return 2
	}
	ctx := context.Background()
	out := map[string]any{
		"snapshot":      c.Collect(ctx),
		"metrics":       mc.Collect(ctx),
		"local_network": netstate.Check("/proc", "/sys"),
	}
	if err := jsonEncoder().Encode(out); err != nil {
		logger.Error("encoding output", "error", err)
		return 1
	}
	return 0
}

// inContainer reports whether the agent runs in a container: there, the
// executor reads the host report instead.
func inContainer() bool {
	for _, f := range []string{"/.dockerenv", "/run/.containerenv"} {
		if _, err := os.Stat(f); err == nil {
			return true
		}
	}
	return false
}
