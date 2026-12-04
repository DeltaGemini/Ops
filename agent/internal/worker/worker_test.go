// SPDX-License-Identifier: AGPL-3.0-or-later

package worker

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"ops/agent/internal/portscan"
	"ops/agent/internal/scanner"
)

type fakeScanner struct {
	version string
	missing bool
	scanned []scanner.Job
}

func (f *fakeScanner) Info(context.Context) (scanner.Info, error) {
	if f.missing {
		return scanner.Info{Name: "trivy"}, errors.New("no scanner at /scanner/trivy")
	}
	return scanner.Info{Name: "trivy", Version: f.version}, nil
}

func (f *fakeScanner) Scan(_ context.Context, job scanner.Job) scanner.Result {
	f.scanned = append(f.scanned, job)
	return scanner.Result{Digest: job.Digest, OK: true, Counts: scanner.Counts{High: 1}}
}

func fp(s *httptest.Server) string {
	sum := sha256.Sum256(s.Certificate().Raw)
	return "sha256:" + hex.EncodeToString(sum[:])
}

func TestLoad(t *testing.T) {
	key := filepath.Join(t.TempDir(), "key")
	os.WriteFile(key, []byte("opsw_x\n"), 0o600)
	fps := "sha256:" + strings.Repeat("a", 64) + ",sha256:" + strings.Repeat("b", 64)
	env := map[string]string{"OPS_HUB_URLS": "wss://node-a.example.internal:8443, https://198.51.100.2:8443",
		"OPS_HUB_FINGERPRINTS": fps, "OPS_WORKER_KEY_FILE": key}
	c, err := Load(func(k string) string { return env[k] })
	if err != nil {
		t.Fatal(err)
	}
	if c.Hubs[0].URL != "https://node-a.example.internal:8443" || c.Hubs[1].URL != "https://198.51.100.2:8443" || c.Key != "opsw_x" {
		t.Fatalf("%+v", c)
	}
	if c.Trivy != "/scanner/trivy" || c.CacheDir != "/cache" || c.Timeout != 15*time.Minute {
		t.Fatalf("defaults %+v", c)
	}
	env["OPS_HUB_URLS"] = "http://node-a:8443"
	if _, err := Load(func(k string) string { return env[k] }); err == nil {
		t.Fatal("plain http must be refused")
	}
}

func TestRoundAsksTheHubInControl(t *testing.T) {
	standby := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "not in control", http.StatusConflict)
	}))
	defer standby.Close()
	var results []map[string]any
	var auth string
	primary := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		auth = r.Header.Get("Authorization")
		switch r.URL.Path {
		case "/worker/v1/poll":
			io.WriteString(w, `{"jobs":[{"digest":"sha256:1","ref":"x","platform":"linux/amd64","image":"x"}],"wait":0}`)
		case "/worker/v1/results":
			var m map[string]any
			json.NewDecoder(r.Body).Decode(&m)
			results = append(results, m)
			io.WriteString(w, `{"ok":true}`)
		}
	}))
	defer primary.Close()
	sc := &fakeScanner{version: "0.76.2"}
	w := &Worker{
		Config:  &Config{Key: "opsw_x", Hubs: []Hub{{URL: standby.URL, Fingerprint: fp(standby)}, {URL: primary.URL, Fingerprint: fp(primary)}}},
		Scanner: sc, Version: "test", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Client: HTTPClient, Retry: time.Minute, MaxWait: 10 * time.Minute,
	}
	if wait := w.Round(context.Background()); wait != 0 {
		t.Fatalf("wait %v", wait)
	}
	if len(sc.scanned) != 1 || len(results) != 1 || results[0]["ok"] != true || auth != "Bearer opsw_x" {
		t.Fatalf("scanned %v results %v auth %q", sc.scanned, results, auth)
	}
	if err := w.Ping(context.Background(), w.Config.Hubs[0]); err != ErrNotInControl {
		t.Fatalf("ping: %v", err)
	}
}

func TestAWrongFingerprintIsRefused(t *testing.T) {
	hits := 0
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { hits++ }))
	defer s.Close()
	sc := &fakeScanner{version: "0.76.2"}
	w := &Worker{
		Config:  &Config{Key: "k", Hubs: []Hub{{URL: s.URL, Fingerprint: "sha256:" + strings.Repeat("0", 64)}}},
		Scanner: sc, Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Client: HTTPClient,
		Retry: time.Minute, MaxWait: 10 * time.Minute,
	}
	if wait := w.Round(context.Background()); wait != time.Minute || hits != 0 || len(sc.scanned) != 0 {
		t.Fatalf("wait %v hits %d", wait, hits)
	}
}

func TestABannedScannerAsksForNothing(t *testing.T) {
	hits := 0
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { hits++ }))
	defer s.Close()
	w := &Worker{
		Config:  &Config{Key: "k", Hubs: []Hub{{URL: s.URL, Fingerprint: fp(s)}}},
		Scanner: &fakeScanner{version: "0.69.4"}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Client: HTTPClient, Retry: time.Minute, MaxWait: 10 * time.Minute,
	}
	if w.Round(context.Background()); hits != 0 {
		t.Fatal("a compromised scanner must not ask for work")
	}
}

func TestNoScannerYetAsksForNothing(t *testing.T) {
	hits := 0
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { hits++ }))
	defer s.Close()
	w := &Worker{
		Config:  &Config{Key: "k", Hubs: []Hub{{URL: s.URL, Fingerprint: fp(s)}}},
		Scanner: &fakeScanner{missing: true}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Client: HTTPClient, Retry: time.Minute, MaxWait: 10 * time.Minute,
	}
	if wait := w.Round(context.Background()); wait != time.Minute || hits != 0 {
		t.Fatalf("wait %v hits %d", wait, hits)
	}
}

type fakePorts struct{ jobs []portscan.Job }

func (f *fakePorts) Scan(_ context.Context, job portscan.Job) portscan.Result {
	f.jobs = append(f.jobs, job)
	return portscan.Result{ID: job.ID, Address: job.Address, OK: true, Open: []int{22}}
}

func TestRoundRunsPortScans(t *testing.T) {
	var got map[string]any
	var asked map[string]any
	hub := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/worker/v1/poll":
			json.NewDecoder(r.Body).Decode(&asked)
			io.WriteString(w, `{"jobs":[],"port_scans":[{"id":"node-a","address":"10.0.0.5"}],"wait":30}`)
		case "/worker/v1/ports":
			json.NewDecoder(r.Body).Decode(&got)
			io.WriteString(w, `{"ok":true}`)
		}
	}))
	defer hub.Close()
	ports := &fakePorts{}
	w := &Worker{
		Config:  &Config{Key: "k", Hubs: []Hub{{URL: hub.URL, Fingerprint: fp(hub)}}},
		Scanner: &fakeScanner{version: "0.76.2"}, Ports: ports, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Client: HTTPClient, Retry: time.Minute, MaxWait: 10 * time.Minute,
	}
	if wait := w.Round(context.Background()); wait != 30*time.Second {
		t.Fatalf("wait %v", wait)
	}
	if asked["port_scan"] != true || len(ports.jobs) != 1 || got["id"] != "node-a" || got["ok"] != true {
		t.Fatalf("asked %v jobs %v got %v", asked, ports.jobs, got)
	}
}
