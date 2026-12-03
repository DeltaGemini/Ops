// SPDX-License-Identifier: AGPL-3.0-or-later

package hubconn

import (
	"bufio"
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
)

// A hub that sends one exec command after the welcome and reports the
// agent's exec_result.
func commandHub(results chan<- map[string]any) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer c.CloseNow()
		ctx := r.Context()
		wsjson.Write(ctx, c, map[string]any{"type": "welcome", "hub_name": "test", "role": "primary", "term": 1, "interval": 2})
		wsjson.Write(ctx, c, map[string]any{
			"type": "exec", "request": "r1",
			"envelope": map[string]string{"payload": "cGF5bG9hZA==", "sig": "c2ln", "hub": "test"},
		})
		for {
			var m map[string]any
			if err := wsjson.Read(ctx, c, &m); err != nil {
				return
			}
			if m["type"] == "exec_result" {
				results <- m
			}
		}
	})
}

func agentFor(srv *httptest.Server, socket string) *Agent {
	return &Agent{Config: &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second, ExecutorSocket: socket,
		Hubs: []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}},
	}, Source: staticSource{}, Version: "test", Log: quietLog()}
}

func TestRelaysCommandsToTheExecutor(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "ex.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	got := make(chan string, 1)
	go func() {
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		line, _ := bufio.NewReader(conn).ReadString('\n')
		got <- line
		conn.Write([]byte(`{"id":"cmd-1","status":"done","preview":"docker compose pull app"}` + "\n"))
	}()

	results := make(chan map[string]any, 1)
	srv := httptest.NewTLSServer(commandHub(results))
	defer srv.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go agentFor(srv, sock).Run(ctx)

	select {
	case line := <-got:
		var env map[string]string
		if err := json.Unmarshal([]byte(line), &env); err != nil || env["sig"] != "c2ln" {
			t.Fatalf("executor got %q", line)
		}
	case <-ctx.Done():
		t.Fatal("executor never got the envelope")
	}
	select {
	case m := <-results:
		res, _ := m["result"].(map[string]any)
		if m["request"] != "r1" || res["status"] != "done" || res["preview"] != "docker compose pull app" {
			t.Fatalf("hub got %v", m)
		}
	case <-ctx.Done():
		t.Fatal("hub never got the result")
	}
}

func TestNoExecutorIsAnAnswerNotAnError(t *testing.T) {
	results := make(chan map[string]any, 1)
	srv := httptest.NewTLSServer(commandHub(results))
	defer srv.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go agentFor(srv, "").Run(ctx)
	select {
	case m := <-results:
		res, _ := m["result"].(map[string]any)
		if res["status"] != "refused" || !strings.Contains(res["error"].(string), "no executor") {
			t.Fatalf("hub got %v", m)
		}
	case <-ctx.Done():
		t.Fatal("no answer")
	}
}
