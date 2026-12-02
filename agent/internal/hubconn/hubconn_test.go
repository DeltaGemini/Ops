// SPDX-License-Identifier: AGPL-3.0-or-later

package hubconn

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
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
	err := a.session(context.Background(), cfg.Hubs[0], nil)
	if err == nil || !strings.Contains(err.Error(), "does not match the pinned") {
		t.Fatalf("expected a fingerprint error, got %v", err)
	}
	hub.mu.Lock()
	defer hub.mu.Unlock()
	if len(hub.auth) != 0 {
		t.Fatal("the agent key was sent to a hub with the wrong certificate")
	}
}

func TestFallsBackToSecondHub(t *testing.T) {
	hub := &fakeHub{got: make(chan struct{})}
	srv := httptest.NewTLSServer(hub.handler(t))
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
	case <-hub.got:
	case <-ctx.Done():
		t.Fatal("agent did not fall back to the second hub")
	}
}

func TestReturnsToPrimaryWhenItIsBack(t *testing.T) {
	standby := &fakeHub{got: make(chan struct{})}
	sb := httptest.NewTLSServer(standby.handler(t))
	defer sb.Close()

	// The primary starts down: reserve an address and close it.
	primary := &fakeHub{got: make(chan struct{})}
	pr := httptest.NewUnstartedServer(primary.handler(t))
	pr.StartTLS()
	prURL, prFP := "wss://"+strings.TrimPrefix(pr.URL, "https://"), fingerprintOf(pr)
	addr := pr.Listener.Addr().String()
	pr.Close()

	cfg := &config.Config{
		Key: "opsn_example", Interval: 10 * time.Second,
		Hubs: []config.Hub{
			{URL: prURL, Fingerprint: prFP},
			{URL: "wss://" + strings.TrimPrefix(sb.URL, "https://"), Fingerprint: fingerprintOf(sb)},
		},
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	a := &Agent{Config: cfg, Source: staticSource{}, Log: quietLog(),
		MinBackoff: 10 * time.Millisecond, ReturnCheck: 50 * time.Millisecond}
	go a.Run(ctx)
	select {
	case <-standby.got:
	case <-ctx.Done():
		t.Fatal("agent did not fall back to the standby")
	}

	// Bring the primary back on the same address and certificate.
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		t.Skipf("could not reuse the address: %v", err)
	}
	back := httptest.NewUnstartedServer(primary.handler(t))
	back.Listener.Close()
	back.Listener = ln
	back.TLS = pr.TLS
	back.StartTLS()
	defer back.Close()
	select {
	case <-primary.got:
	case <-ctx.Done():
		t.Fatal("agent did not move back to the primary")
	}
	if !a.offlineSince.IsZero() || len(a.pending) != 0 {
		t.Fatalf("moving hubs must not count as an outage: %+v", a.pending)
	}
}

func TestReachableNeedsTheRightCertificate(t *testing.T) {
	srv := httptest.NewTLSServer(http.NotFoundHandler())
	defer srv.Close()
	h := config.Hub{URL: "wss://" + strings.TrimPrefix(srv.URL, "https://"), Fingerprint: fingerprintOf(srv)}
	if !reachable(context.Background(), h) {
		t.Fatal("hub with the pinned certificate should be reachable")
	}
	h.Fingerprint = "sha256:" + strings.Repeat("0", 64)
	if reachable(context.Background(), h) {
		t.Fatal("a hub with another certificate must not count as reachable")
	}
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
	a.markOffline(time.Now().Add(-time.Minute))
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	go a.session(ctx, cfg.Hubs[0], nil)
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
	a := &Agent{}
	now := time.Now()
	a.markOffline(now)
	a.markOnline(now.Add(3 * time.Second))
	if len(a.pending) != 0 {
		t.Fatalf("pending %v", a.pending)
	}
	a.markOffline(now)
	a.markOnline(now.Add(30 * time.Second))
	if len(a.pending) != 1 || a.pending[0].LocalNetwork != "unknown" {
		t.Fatalf("pending %v", a.pending)
	}
}
