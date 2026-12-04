// SPDX-License-Identifier: AGPL-3.0-or-later

package hubconn

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
	"ops/agent/internal/hostreport"
	"ops/agent/internal/metrics"
	"ops/agent/internal/snapshot"
)

type staticSource struct{}

func (staticSource) Collect(context.Context) snapshot.Snapshot {
	return snapshot.Snapshot{Type: "snapshot", Containers: []snapshot.Container{{Name: "jellyfin"}}}
}

type fakeHub struct {
	mu       sync.Mutex
	auth     []string
	messages []map[string]any
	got      chan struct{}
	after    []map[string]any // sent after the welcome
}

func (f *fakeHub) handler(t *testing.T) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != path {
			http.NotFound(w, r)
			return
		}
		f.mu.Lock()
		f.auth = append(f.auth, r.Header.Get("Authorization"))
		f.mu.Unlock()
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer c.CloseNow()
		ctx := r.Context()
		wsjson.Write(ctx, c, map[string]any{"type": "welcome", "hub_name": "test", "role": "primary", "term": 1, "interval": 2})
		for _, m := range f.after {
			wsjson.Write(ctx, c, m)
		}
		for {
			var m map[string]any
			if err := wsjson.Read(ctx, c, &m); err != nil {
				return
			}
			f.mu.Lock()
			f.messages = append(f.messages, m)
			n := len(f.messages)
			f.mu.Unlock()
			if n == 2 {
				close(f.got)
			}
		}
	})
}

func fingerprintOf(srv *httptest.Server) string {
	sum := sha256.Sum256(srv.Certificate().Raw)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func quietLog() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func TestConnectsWithPinnedCertificate(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(hub.handler(t))
	defer srv.Close()

	cfg := &config.Config{
		Key:      "opsn_example",
		Interval: 10 * time.Second,
		Hubs:     []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	a := &Agent{Config: cfg, Source: staticSource{}, Version: "test", Log: quietLog()}
	go a.Run(ctx)

	select {
	case <-hub.got:
	case <-ctx.Done():
		t.Fatal("hub never received hello and snapshot")
	}
	hub.mu.Lock()
	defer hub.mu.Unlock()
	if hub.auth[0] != "Bearer opsn_example" {
		t.Fatalf("auth header %q", hub.auth[0])
	}
	if hub.messages[0]["type"] != "hello" || hub.messages[1]["type"] != "snapshot" {
		t.Fatalf("messages: %v", hub.messages)
	}
}

func TestRejectsWrongFingerprint(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(hub.handler(t))
	defer srv.Close()
	wrong := "sha256:" + strings.Repeat("0", 64)
	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second,
		Hubs: []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: wrong}},
	}
	a := &Agent{Config: cfg, Source: staticSource{}, Log: quietLog()}
	err := a.session(context.Background(), cfg.Hubs[0], &link{})
	if err == nil || !strings.Contains(err.Error(), "does not match the pinned") {
		t.Fatalf("expected a fingerprint error, got %v", err)
	}
	hub.mu.Lock()
	defer hub.mu.Unlock()
	if len(hub.auth) != 0 {
		t.Fatal("the agent key was sent to a hub with the wrong certificate")
	}
}

func TestReportsToEveryHubAtOnce(t *testing.T) {
	first := &fakeHub{got: make(chan struct{})}
	s1 := httptest.NewTLSServer(first.handler(t))
	defer s1.Close()
	second := &fakeHub{got: make(chan struct{})}
	s2 := httptest.NewTLSServer(second.handler(t))
	defer s2.Close()
	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second,
		Hubs: []config.Hub{
			{URL: "wss://" + strings.TrimPrefix(s1.URL, "https://"), Fingerprint: fingerprintOf(s1)},
			{URL: "wss://" + strings.TrimPrefix(s2.URL, "https://"), Fingerprint: fingerprintOf(s2)},
		},
	}
	src := &countingSource{}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	a := &Agent{Config: cfg, Source: src, Log: quietLog()}
	go a.Run(ctx)
	for _, h := range []*fakeHub{first, second} {
		select {
		case <-h.got:
		case <-ctx.Done():
			t.Fatal("a hub never received hello and snapshot")
		}
	}
	// Both hubs were served from one read of Docker.
	if n := src.count(); n != 1 {
		t.Fatalf("snapshot collected %d times for two hubs", n)
	}
}

func TestOneHubDownDoesNotStopTheOther(t *testing.T) {
	up := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(up.handler(t))
	defer srv.Close()
	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second,
		Hubs: []config.Hub{
			{URL: "wss://127.0.0.1:1", Fingerprint: "sha256:" + strings.Repeat("0", 64)}, // nothing listens here
			{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)},
		},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	a := &Agent{Config: cfg, Source: staticSource{}, Log: quietLog(), MinBackoff: 10 * time.Millisecond}
	go a.Run(ctx)
	select {
	case <-up.got:
	case <-ctx.Done():
		t.Fatal("the reachable hub got nothing while the other was down")
	}
}

type countingSource struct {
	mu sync.Mutex
	n  int
}

func (c *countingSource) Collect(context.Context) snapshot.Snapshot {
	c.mu.Lock()
	c.n++
	c.mu.Unlock()
	return snapshot.Snapshot{Type: "snapshot"}
}

func (c *countingSource) count() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.n
}

type fakeMetrics struct{}

func (fakeMetrics) Enabled() bool { return true }
func (fakeMetrics) Collect(context.Context) metrics.Metrics {
	return metrics.Metrics{Type: "metrics", Temps: []metrics.Reading{{Label: "cpu", Value: 50, Unit: "C"}}}
}

func TestSendsMetricsAndOutageReport(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(hub.handler(t))
	defer srv.Close()
	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second, MetricsInterval: time.Hour,
		Hubs: []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}},
	}
	a := &Agent{Config: cfg, Source: staticSource{}, Metrics: fakeMetrics{}, Log: quietLog(),
		NetCheck: func() string { return "down" }}
	// Pretend the hub was unreachable for a minute before this session.
	l := &link{}
	l.markOffline(time.Now().Add(-time.Minute), a.NetCheck)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go a.session(ctx, cfg.Hubs[0], l)
	deadline := time.After(4 * time.Second)
	for {
		hub.mu.Lock()
		n := len(hub.messages)
		hub.mu.Unlock()
		if n >= 4 {
			break
		}
		select {
		case <-deadline:
			t.Fatalf("hub got %d messages", n)
		case <-time.After(20 * time.Millisecond):
		}
	}
	hub.mu.Lock()
	defer hub.mu.Unlock()
	types := []any{}
	for _, m := range hub.messages[:4] {
		types = append(types, m["type"])
	}
	want := []any{"hello", "outage_report", "metrics", "snapshot"}
	for i := range want {
		if types[i] != want[i] {
			t.Fatalf("message order %v, want %v", types, want)
		}
	}
	report := hub.messages[1]["outages"].([]any)[0].(map[string]any)
	if report["local_network"] != "down" || report["end"].(float64)-report["start"].(float64) < 59 {
		t.Fatalf("report %v", report)
	}
}

func TestShortBlipsAreNotReported(t *testing.T) {
	l := &link{}
	now := time.Now()
	l.markOffline(now, nil)
	l.markOnline(now.Add(3 * time.Second))
	if len(l.pending) != 0 {
		t.Fatalf("pending %v", l.pending)
	}
	l.markOffline(now, nil)
	l.markOnline(now.Add(30 * time.Second))
	if len(l.pending) != 1 || l.pending[0].LocalNetwork != "unknown" {
		t.Fatalf("pending %v", l.pending)
	}
}

func TestSendsTheHostReport(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(hub.handler(t))
	defer srv.Close()
	cfg := &config.Config{
		Key: "opsn_example", Interval: 200 * time.Millisecond,
		Hubs: []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}},
	}
	a := &Agent{Config: cfg, Source: staticSource{}, Log: quietLog(),
		HostReport: func(context.Context) hostreport.Report {
			return hostreport.Report{CollectedAt: 42, Source: "agent", Problems: []string{}}
		}}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go a.Run(ctx)
	deadline := time.After(4 * time.Second)
	for {
		hub.mu.Lock()
		var got map[string]any
		for _, m := range hub.messages {
			if m["type"] == "host_report" {
				got = m
			}
		}
		hub.mu.Unlock()
		if got != nil {
			if got["report"].(map[string]any)["collected_at"] != float64(42) {
				t.Fatalf("%v", got)
			}
			return
		}
		select {
		case <-deadline:
			t.Fatal("no host report sent")
		case <-time.After(20 * time.Millisecond):
		}
	}
}

func TestSendsLiveReadingsOnlyWhileAsked(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{}), after: []map[string]any{{"type": "live", "every": 1, "for": 1.5}}}
	srv := httptest.NewTLSServer(hub.handler(t))
	defer srv.Close()
	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second, MetricsInterval: time.Hour,
		Hubs: []config.Hub{{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}},
	}
	a := &Agent{Config: cfg, Source: staticSource{}, Metrics: fakeMetrics{}, Log: quietLog(),
		NetCheck: func() string { return "up" }}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	go a.session(ctx, cfg.Hubs[0], &link{})
	count := func() int {
		hub.mu.Lock()
		defer hub.mu.Unlock()
		n := 0
		for _, m := range hub.messages {
			if m["type"] == "live_metrics" {
				n++
			}
		}
		return n
	}
	time.Sleep(2500 * time.Millisecond)
	n := count()
	if n < 2 {
		t.Fatalf("got %d live readings while asked", n)
	}
	time.Sleep(1200 * time.Millisecond)
	if count() != n {
		t.Fatal("live readings went on after the request ran out")
	}
	if _, ok := clampLive(hubMessage{Every: 0.01, For: 999}); !ok {
		t.Fatal("clamp refused")
	}
	if r, _ := clampLive(hubMessage{Every: 0.01, For: 999}); r.every != liveMin || r.span != liveMaxSpan {
		t.Fatalf("clamp %+v", r)
	}
}
