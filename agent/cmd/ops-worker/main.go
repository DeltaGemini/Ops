// SPDX-License-Identifier: AGPL-3.0-or-later

// Command ops-worker scans container images for known vulnerabilities for
// an Ops hub.
//
// It runs as a container next to an agent, on a node with memory to spare.
// It dials out to the hubs' agent endpoint with its worker key, asks the
// hub in control for an image, scans it straight from its registry with the
// scanner the Trivy helper container provides, and sends back a compact
// result. It opens no port and has no access to Docker.
//
//	ops-worker            run
//	ops-worker check      check the config, the scanner and each hub, scan nothing
//	ops-worker version
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"ops/agent/internal/portscan"
	"ops/agent/internal/scanner"
	"ops/agent/internal/worker"
)

// version is set at build time with -ldflags "-X main.version=…".
var version = "dev"

func main() {
	flag.Usage = func() {
		fmt.Fprintf(os.Stderr, "usage: ops-worker [check | version]\n")
	}
	flag.Parse()
	cmd := flag.Arg(0)
	if cmd == "version" {
		fmt.Println(version)
		return
	}
	if cmd != "" && cmd != "check" {
		flag.Usage()
		os.Exit(2)
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	cfg, err := worker.Load(os.Getenv)
	if err != nil {
		log.Error("configuration error", "error", err)
		os.Exit(2)
	}
	if err := os.MkdirAll(cfg.TempDir, 0o700); err != nil {
		log.Error("the cache directory isn't writable", "dir", cfg.CacheDir, "error", err)
		os.Exit(2)
	}
	sc := &scanner.Trivy{Binary: cfg.Trivy, CacheDir: cfg.CacheDir, TempDir: cfg.TempDir, Timeout: cfg.Timeout,
		Run: scanner.ExecRunner{}}
	w := &worker.Worker{Config: cfg, Scanner: sc, Version: version, Log: log, Client: worker.HTTPClient}
	if cfg.PortScan {
		w.Ports = &portscan.Scanner{}
	}

	if cmd == "check" {
		os.Exit(check(w))
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	info, err := sc.Info(ctx)
	if err != nil {
		// Keep running: the worker asks for no work until the scanner runs.
		log.Warn("the scanner doesn't run yet", "error", err)
	}
	log.Info("starting ops-worker", "version", version, "name", cfg.Name, "scanner", info.Name+" "+info.Version,
		"database", info.DBUpdatedAt, "hubs", len(cfg.Hubs), "port_scans", cfg.PortScan)
	w.Run(ctx)
}

// check confirms the scanner runs and each hub accepts the key. It asks no
// hub for work.
func check(w *worker.Worker) int {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	ok := true
	// Keys from add-worker are "opsw_" and 43 more characters; a shorter
	// one was usually cut off when copied from a wrapped line.
	if k := w.Config.Key; strings.HasPrefix(k, "opsw_") && len(k) != 48 {
		fmt.Printf("key: WARNING: the key is %d characters long, not 48: it may have been cut off when copied\n", len(k))
	}
	info, err := w.Scanner.Info(ctx)
	switch {
	case err != nil:
		ok = false
		fmt.Println("scanner: FAIL:", err)
	case scanner.Banned(info.Name, info.Version):
		ok = false
		fmt.Printf("scanner: FAIL: %s %s is a compromised release\n", info.Name, info.Version)
	default:
		db := info.DBUpdatedAt
		if db == "" {
			db = "not downloaded yet (the first scan downloads it)"
		}
		fmt.Printf("scanner: ok (%s %s, database %s)\n", info.Name, info.Version, db)
	}
	for _, h := range w.Config.Hubs {
		err := w.Ping(ctx, h)
		switch {
		case errors.Is(err, worker.ErrNotInControl):
			fmt.Printf("%s: ok (key accepted; this hub isn't in control, so the worker asks the other one)\n", h.URL)
		case err != nil:
			ok = false
			fmt.Printf("%s: FAIL: %v\n", h.URL, err)
		default:
			fmt.Printf("%s: ok (key accepted; in control)\n", h.URL)
		}
	}
	if !ok {
		return 1
	}
	return 0
}
