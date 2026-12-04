// SPDX-License-Identifier: AGPL-3.0-or-later

// Package worker asks the hub in control for images to scan, scans them
// and sends the results back.
//
// Like the agent, the worker only dials out: it opens no port. It knows
// both hubs and asks them in turn; a hub that isn't in control answers 409
// and the worker moves on. Each hub's certificate is pinned by fingerprint.
package worker

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"ops/agent/internal/hubconn"
	"ops/agent/internal/portscan"
	"ops/agent/internal/scanner"
)

// Hub is one hub's agent endpoint.
type Hub struct {
	URL         string // https://host:8443
	Fingerprint string // "sha256:<hex>"
}

type Config struct {
	Name     string
	Hubs     []Hub
	Key      string
	Trivy    string
	CacheDir string
	TempDir  string
	Timeout  time.Duration
	// PortScan lets the hub hand this worker port scans of the nodes.
	PortScan bool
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

// Load reads the configuration using getenv (os.Getenv in production). The
// hub URLs and fingerprints are the same values the agents use.
func Load(getenv func(string) string) (*Config, error) {
	c := &Config{
		Name:     strings.TrimSpace(getenv("OPS_WORKER_NAME")),
		Trivy:    strings.TrimSpace(getenv("OPS_TRIVY")),
		CacheDir: strings.TrimSpace(getenv("OPS_CACHE_DIR")),
		Timeout:  15 * time.Minute,
		PortScan: true,
	}
	switch v := strings.ToLower(strings.TrimSpace(getenv("OPS_PORT_SCAN"))); v {
	case "", "on", "true", "yes":
	case "off", "false", "no":
		c.PortScan = false
	default:
		return nil, fmt.Errorf("OPS_PORT_SCAN must be on or off, got %q", v)
	}
	if c.Trivy == "" {
		c.Trivy = "/scanner/trivy"
	}
	if c.CacheDir == "" {
		c.CacheDir = "/cache"
	}
	c.TempDir = c.CacheDir + "/tmp"
	if v := strings.TrimSpace(getenv("OPS_SCAN_TIMEOUT")); v != "" {
		mins, err := strconv.Atoi(v)
		if err != nil || mins < 1 || mins > 120 {
			return nil, fmt.Errorf("OPS_SCAN_TIMEOUT must be whole minutes between 1 and 120, got %q", v)
		}
		c.Timeout = time.Duration(mins) * time.Minute
	}
	urls := split(getenv("OPS_HUB_URLS"))
	fps := split(strings.ToLower(getenv("OPS_HUB_FINGERPRINTS")))
	if len(urls) == 0 {
		return nil, errors.New("OPS_HUB_URLS is required (the hubs' agent endpoints, comma-separated)")
	}
	for i, raw := range urls {
		u, err := url.Parse(raw)
		if err != nil || u.Host == "" || (u.Scheme != "wss" && u.Scheme != "https") {
			return nil, fmt.Errorf("hub URL %q must start with wss:// or https://", raw)
		}
		if i >= len(fps) || !fingerprintRE.MatchString(fps[i]) {
			return nil, fmt.Errorf("hub %s needs a fingerprint in OPS_HUB_FINGERPRINTS (sha256:<64 hex>), in the same order as OPS_HUB_URLS", raw)
		}
		c.Hubs = append(c.Hubs, Hub{URL: "https://" + u.Host, Fingerprint: fps[i]})
	}
	keyFile := strings.TrimSpace(getenv("OPS_WORKER_KEY_FILE"))
	if keyFile == "" {
		return nil, errors.New("OPS_WORKER_KEY_FILE is required")
	}
	data, err := os.ReadFile(keyFile)
	if err != nil {
		return nil, fmt.Errorf("reading OPS_WORKER_KEY_FILE: %w", err)
	}
	c.Key = strings.TrimSpace(string(data))
	if c.Key == "" {
		return nil, errors.New("the worker key file is empty")
	}
	return c, nil
}

// HTTPClient pins the hub's certificate.
func HTTPClient(h Hub) *http.Client {
	return &http.Client{
		Timeout: 60 * time.Second,
		Transport: &http.Transport{
			Proxy: nil,
			TLSClientConfig: &tls.Config{
				MinVersion: tls.VersionTLS12,
				// Chain and hostname checks are replaced by the fingerprint pin.
				InsecureSkipVerify: true, //nolint:gosec
				VerifyConnection:   hubconn.VerifyFingerprint(h.Fingerprint),
			},
		},
	}
}

// MinGap is the shortest pause between two polls.
const MinGap = 3 * time.Second

// ErrNotInControl means the hub answered 409: ask the other one.
var ErrNotInControl = errors.New("this hub isn't in control")

type pollAnswer struct {
	Jobs      []scanner.Job  `json:"jobs"`
	PortScans []portscan.Job `json:"port_scans"`
	Wait      int            `json:"wait"`
	Refused   string         `json:"refused"`
}

// PortScanner checks which TCP ports of a node answer.
type PortScanner interface {
	Scan(ctx context.Context, job portscan.Job) portscan.Result
}

type Worker struct {
	Config  *Config
	Scanner scanner.Scanner
	// Ports runs the hub's port scans; nil means this worker doesn't scan ports.
	Ports   PortScanner
	Version string
	Log     *slog.Logger
	// Client returns the HTTP client for a hub; tests replace it.
	Client func(Hub) *http.Client
	// Pause between rounds when no hub answers, and the longest idle wait.
	Retry, MaxWait time.Duration
}

func (w *Worker) post(ctx context.Context, h Hub, path string, body any, out any) error {
	data, err := json.Marshal(body)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, h.URL+path, bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+w.Config.Key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "ops-worker/"+w.Version)
	resp, err := w.Client(h).Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	answer, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	switch {
	case resp.StatusCode == http.StatusConflict:
		return ErrNotInControl
	case resp.StatusCode != http.StatusOK:
		return fmt.Errorf("%s answered %d: %s", h.URL, resp.StatusCode, strings.TrimSpace(string(answer)))
	}
	if out != nil {
		return json.Unmarshal(answer, out)
	}
	return nil
}

// Ping checks that a hub accepts the worker key, without asking for work.
// ErrNotInControl means the key was accepted by a hub that isn't in control.
func (w *Worker) Ping(ctx context.Context, h Hub) error {
	if w.Client == nil {
		w.Client = HTTPClient
	}
	return w.post(ctx, h, "/worker/v1/hello", map[string]string{"version": w.Version}, nil)
}

// Round asks each hub in turn for work, scans what the hub in control hands
// out and reports it. It returns how long to wait before the next round.
func (w *Worker) Round(ctx context.Context) time.Duration {
	info, err := w.Scanner.Info(ctx)
	if err != nil {
		// Ask for no work until the scanner runs: the helper container may
		// not have copied it yet.
		w.Log.Warn("scanner not ready; asking for no work until it is", "error", err)
		return w.Retry
	}
	if scanner.Banned(info.Name, info.Version) {
		w.Log.Error("this scanner release is compromised and must not be used; replace the worker image",
			"scanner", info.Name, "version", info.Version)
		return w.MaxWait
	}
	poll := map[string]any{"version": w.Version, "scanner": info, "port_scan": w.Ports != nil}
	for _, h := range w.Config.Hubs {
		var ans pollAnswer
		err := w.post(ctx, h, "/worker/v1/poll", poll, &ans)
		if errors.Is(err, ErrNotInControl) {
			continue
		}
		if err != nil {
			w.Log.Info("hub unreachable", "hub", h.URL, "error", err)
			continue
		}
		if ans.Refused != "" {
			w.Log.Error("the hub refused this worker", "hub", h.URL, "reason", ans.Refused)
		}
		for _, job := range ans.Jobs {
			start := time.Now()
			res := w.Scanner.Scan(ctx, job)
			if ctx.Err() != nil {
				return 0
			}
			w.Log.Info("scanned", "image", job.Image, "digest", job.Digest[:min(19, len(job.Digest))],
				"ok", res.OK, "error", res.Error, "critical", res.Counts.Critical, "high", res.Counts.High,
				"seconds", int(time.Since(start).Seconds()))
			if err := w.post(ctx, h, "/worker/v1/results", res, nil); err != nil {
				w.Log.Warn("couldn't report the scan; it will be handed out again", "hub", h.URL, "error", err)
			}
		}
		for _, job := range ans.PortScans {
			if w.Ports == nil {
				break
			}
			res := w.Ports.Scan(ctx, job)
			if ctx.Err() != nil {
				return 0
			}
			w.Log.Info("port scan", "node", job.ID, "ok", res.OK, "error", res.Error, "open", len(res.Open),
				"filtered", res.Filtered, "seconds", res.Seconds)
			if err := w.post(ctx, h, "/worker/v1/ports", res, nil); err != nil {
				w.Log.Warn("couldn't report the port scan; it will be handed out again", "hub", h.URL, "error", err)
			}
		}
		wait := time.Duration(ans.Wait) * time.Second
		if wait > w.MaxWait {
			wait = w.MaxWait
		}
		return wait
	}
	return w.Retry
}

// Run keeps asking for work until ctx is cancelled.
func (w *Worker) Run(ctx context.Context) {
	if w.Client == nil {
		w.Client = HTTPClient
	}
	if w.Retry == 0 {
		w.Retry = time.Minute
	}
	if w.MaxWait == 0 {
		w.MaxWait = 10 * time.Minute
	}
	for {
		// The hub allows one poll every 2 s, so even "go on" waits a little.
		wait := max(w.Round(ctx), MinGap)
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}
