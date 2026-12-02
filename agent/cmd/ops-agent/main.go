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
	"syscall"

	"ops/agent/internal/config"
	"ops/agent/internal/docker"
	"ops/agent/internal/hubconn"
	"ops/agent/internal/snapshot"
)

// version is set at build time with -ldflags "-X main.version=…".
var version = "dev"

func main() {
	showVersion := flag.Bool("version", false, "print the version and exit")
	once := flag.Bool("once", false, "collect one snapshot, print it as JSON and exit (no hub connection)")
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

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	logger.Info("ops-agent starting", "version", version, "hubs", len(cfg.Hubs), "docker", cfg.DockerHost != "")
	agent := &hubconn.Agent{Config: cfg, Source: collector, Version: version, Log: logger}
	agent.Run(ctx)
	logger.Info("ops-agent stopped")
}

func newCollector(dockerHost, hostRoot string) (*snapshot.Collector, error) {
	c := &snapshot.Collector{HostRoot: hostRoot}
	if dockerHost != "" {
		client, err := docker.New(dockerHost)
		if err != nil {
			return nil, err
		}
		c.Docker = client
	}
	return c, nil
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
	snap := c.Collect(context.Background())
	enc := jsonEncoder()
	if err := enc.Encode(snap); err != nil {
		logger.Error("encoding snapshot", "error", err)
		return 1
	}
	return 0
}
