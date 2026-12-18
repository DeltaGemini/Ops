// SPDX-License-Identifier: AGPL-3.0-or-later

// Command ops-executor runs signed update commands from an Ops hub.
//
// It runs as a systemd service on nodes whose containers Ops may update.
// It opens no network port: the local agent hands it commands over a Unix
// socket that only root and the agent's group can open. It accepts only
// preview, pull_image, redeploy_stack and rollback, each for one container,
// start_container, stop_container and restart_container when the config
// turns them on, the read-only host_report, wake (one Wake-on-LAN packet),
// and shutdown and reboot when the config turns them on, each signed by a hub whose public key is in
// its config, and it writes every command and result to a local audit log.
//
//	ops-executor                  run (as the systemd service does)
//	ops-executor check            check the config and the tools, change nothing
//	ops-executor preview NAME     show what an update of container NAME would run
//	ops-executor host-report      print the host report the hub would get, change nothing
//	ops-executor version
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"ops/agent/internal/executor"
	"ops/agent/internal/hostreport"
)

// version is set at build time with -ldflags "-X main.version=…".
var version = "dev"

func main() {
	configPath := flag.String("config", executor.DefaultConfig, "config file")
	flag.Usage = func() {
		fmt.Fprintf(os.Stderr, "usage: ops-executor [-config FILE] [check | preview CONTAINER | host-report | version]\n")
		flag.PrintDefaults()
	}
	flag.Parse()
	args := flag.Args()
	cmd := ""
	if len(args) > 0 {
		cmd = args[0]
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

	switch cmd {
	case "version":
		fmt.Println(version)
		return
	case "check":
		os.Exit(check(*configPath))
	case "preview":
		if len(args) != 2 {
			flag.Usage()
			os.Exit(2)
		}
		os.Exit(preview(*configPath, args[1]))
	case "host-report":
		r := &hostreport.Reader{Run: hostreport.ExecRunner{}, Root: "/", Source: "executor", AsRoot: os.Geteuid() == 0}
		out, _ := json.MarshalIndent(r.Read(context.Background()), "", "  ")
		fmt.Println(string(out))
		return
	case "":
	default:
		flag.Usage()
		os.Exit(2)
	}

	cfg, keys, err := executor.LoadConfig(*configPath)
	if err != nil {
		log.Error("configuration error", "error", err)
		os.Exit(2)
	}
	if os.Geteuid() != 0 {
		log.Error("ops-executor must run as root: it runs the deploy tool and reads root-only host files")
		os.Exit(2)
	}
	state, err := executor.LoadState(cfg.State)
	if err != nil {
		log.Error("state error", "error", err)
		os.Exit(2)
	}
	ex := &executor.Executor{
		Node: cfg.Node, Keys: keys, Window: time.Duration(cfg.MaxSkew) * time.Second,
		State: state, Audit: executor.NewAudit(cfg.AuditLog),
		Backend:          executor.NewBackend(cfg, executor.ExecRunner{}),
		Host:             &hostreport.Reader{Run: hostreport.ExecRunner{}, Root: "/", Source: "executor", AsRoot: true},
		ContainerControl: cfg.ContainerControl,
		PowerControl:     cfg.PowerControl,
		RollbackKeep:     time.Duration(*cfg.RollbackKeepDays) * 24 * time.Hour,
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	log.Info("starting ops-executor", "version", version, "node", cfg.Node, "backend", ex.Backend.Name(),
		"hubs", len(keys), "term", state.CurrentTerm(), "audit_log", cfg.AuditLog)
	go ex.RunExpiry(ctx, log)
	if err := executor.Serve(ctx, cfg.Socket, cfg.SocketGID, ex, log); err != nil {
		log.Error("stopped", "error", err)
		os.Exit(1)
	}
}

// check reads the config and confirms the tools exist. It changes nothing.
func check(path string) int {
	cfg, keys, err := executor.LoadConfig(path)
	if err != nil {
		fmt.Println("config: FAIL:", err)
		return 1
	}
	fmt.Printf("config: ok (node %s, %d hub keys, socket %s, group %d)\n", cfg.Node, len(keys), cfg.Socket, cfg.SocketGID)
	if cfg.ContainerControl {
		fmt.Println("container control: on (start, stop and restart from the dashboard)")
	} else {
		fmt.Println("container control: off")
	}
	if cfg.PowerControl {
		fmt.Println("power control: on (shut down and reboot from the dashboard)")
	} else {
		fmt.Println("power control: off")
	}
	if *cfg.RollbackKeepDays > 0 {
		fmt.Printf("rollback copies: released %d days after an update, once the container runs and is healthy\n", *cfg.RollbackKeepDays)
	} else {
		fmt.Println("rollback copies: kept until the container's next update")
	}
	if cfg.Backend == "omv" && len(cfg.ComposeRoots) > 0 {
		fmt.Printf("compose fallback: on (containers OpenMediaVault doesn't manage, under %s)\n", strings.Join(cfg.ComposeRoots, ", "))
	}
	ok := true
	r := executor.ExecRunner{}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	tools := [][]string{
		{"docker", "version", "--format", "{{.Server.Version}}"},
		{"omv-compose-run", "--help"},
		{"omv-rpc", "-u", "admin", "Compose", "getFileList", `{"start":0,"limit":-1}`},
	}
	if cfg.Backend == "none" {
		tools = nil
		fmt.Println("backend: none (no containers; host report, wake, and power when turned on)")
	}
	if cfg.PowerControl {
		tools = append(tools, []string{"systemctl", "--version"})
	}
	for _, t := range tools {
		out, errb, err := r.Run(ctx, t[0], t[1:]...)
		if err != nil {
			ok = false
			fmt.Printf("%s: FAIL: %v %s\n", t[0], err, firstLine(errb))
			continue
		}
		if t[0] == "omv-rpc" {
			var list struct {
				Total int `json:"total"`
			}
			if json.Unmarshal(out, &list) != nil {
				ok = false
				fmt.Println("omv-rpc: FAIL: unexpected answer from Compose.getFileList")
				continue
			}
			fmt.Printf("omv-rpc: ok (%d compose files)\n", list.Total)
			continue
		}
		fmt.Printf("%s: ok %s\n", t[0], firstLine(out))
	}
	if st, err := executor.LoadState(cfg.State); err != nil {
		ok = false
		fmt.Println("state: FAIL:", err)
	} else {
		fmt.Printf("state: ok (term %d, %d rollback points)\n", st.Term, len(st.Rollback))
	}
	if !ok {
		return 1
	}
	return 0
}

// preview shows, without running anything, what an update would run.
func preview(path, container string) int {
	cfg, _, err := executor.LoadConfig(path)
	if err != nil {
		fmt.Println("config:", err)
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	b := executor.NewBackend(cfg, executor.ExecRunner{})
	t, err := b.Resolve(ctx, container)
	if err != nil {
		fmt.Println(err)
		return 1
	}
	fmt.Printf("container %s: stack %q, service %s, image %s (%s)\n", t.Container, t.Stack, t.Service, t.ImageRef, t.ImageID)
	if has, err := b.HasImage(ctx, t.ImageID); err == nil && !has {
		fmt.Println("note: Docker no longer has the image this container runs, so an update would keep no rollback copy")
	}
	for _, action := range []string{"pull", "up"} {
		cmd, err := b.Preview(ctx, t, action)
		if err != nil {
			fmt.Println(action+":", err)
			return 1
		}
		fmt.Printf("%s: %s\n", action, cmd)
	}
	return 0
}

func firstLine(b []byte) string {
	s := string(b)
	for i, c := range s {
		if c == '\n' {
			return s[:i]
		}
	}
	if len(s) > 200 {
		return s[:200]
	}
	return s
}
