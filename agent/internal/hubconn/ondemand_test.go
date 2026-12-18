// SPDX-License-Identifier: AGPL-3.0-or-later

package hubconn

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/docker"
	"ops/agent/internal/ondemand"
	"ops/agent/internal/snapshot"
)

type namedSource struct{}

func (namedSource) Collect(context.Context) snapshot.Snapshot {
	return snapshot.Snapshot{Type: "snapshot", Containers: []snapshot.Container{{ID: "0123456789ab", Name: "app"}}}
}

type fakeEngine struct{ logsFor chan string }

func (fakeEngine) Images(context.Context) ([]docker.Image, error) {
	return []docker.Image{{ID: "sha256:aaa", RepoTags: []string{"app:1"}, Size: 10, SharedSize: -1}}, nil
}

func (f fakeEngine) Logs(_ context.Context, id string, _, _ int) ([]byte, bool, error) {
	f.logsFor <- id
	return []byte("2026-12-18T10:00:00Z ready\n"), false, nil
}

// A hub that sends the given requests after the welcome and passes on
// every answer.
func askingHub(asks []map[string]any, answers chan<- map[string]any) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer c.CloseNow()
		ctx := r.Context()
		wsjson.Write(ctx, c, map[string]any{"type": "welcome", "hub_name": "test", "role": "primary", "term": 1, "interval": 2})
		for _, a := range asks {
			wsjson.Write(ctx, c, a)
		}
		for {
			var m map[string]any
			if err := wsjson.Read(ctx, c, &m); err != nil {
				return
			}
			switch m["type"] {
			case "hello", "images_result", "logs_result":
				answers <- m
			}
		}
	})
}

func TestAnswersImageAndLogRequests(t *testing.T) {
	answers := make(chan map[string]any, 10)
	srv := httptest.NewTLSServer(askingHub([]map[string]any{
		{"type": "images", "request": "i1"},
		{"type": "logs", "request": "l1", "container": "app", "lines": 20},
		{"type": "logs", "request": "l2", "container": "not-reported"},
	}, answers))
	defer srv.Close()
	engine := fakeEngine{logsFor: make(chan string, 5)}
	a := agentFor(srv, "")
	a.Source = namedSource{}
	a.OnDemand = &ondemand.Reader{Docker: engine, LogsOn: true}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go a.Run(ctx)

	got := map[string]map[string]any{}
	for len(got) < 4 {
		select {
		case m := <-answers:
			key, _ := m["request"].(string)
			if m["type"] == "hello" {
				key = "hello"
			}
			got[key] = m
		case <-ctx.Done():
			t.Fatalf("only got %v", got)
		}
	}
	if got["hello"]["images"] != true || got["hello"]["logs"] != true {
		t.Errorf("hello: %v", got["hello"])
	}
	images := got["i1"]["result"].(map[string]any)["images"].([]any)
	if len(images) != 1 || images[0].(map[string]any)["id"] != "sha256:aaa" {
		t.Errorf("images: %v", got["i1"])
	}
	lines := got["l1"]["result"].(map[string]any)["lines"].([]any)
	if len(lines) != 1 || lines[0].(map[string]any)["text"] != "ready" {
		t.Errorf("logs: %v", got["l1"])
	}
	if e, _ := got["l2"]["result"].(map[string]any)["error"].(string); !strings.Contains(e, "no container") {
		t.Errorf("unknown container: %v", got["l2"])
	}
	if id := <-engine.logsFor; id != "0123456789ab" {
		t.Errorf("read the log of %q", id)
	}
	select {
	case id := <-engine.logsFor:
		t.Errorf("read a log it shouldn't have: %q", id)
	default:
	}
}

func TestHelloSaysLogsAreOff(t *testing.T) {
	answers := make(chan map[string]any, 10)
	srv := httptest.NewTLSServer(askingHub(nil, answers))
	defer srv.Close()
	a := agentFor(srv, "")
	a.OnDemand = &ondemand.Reader{Docker: fakeEngine{}}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go a.Run(ctx)
	select {
	case m := <-answers:
		if m["images"] != true || m["logs"] != false {
			t.Errorf("hello: %v", m)
		}
	case <-ctx.Done():
		t.Fatal("no hello")
	}
}
