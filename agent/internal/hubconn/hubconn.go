// SPDX-License-Identifier: AGPL-3.0-or-later

// Package hubconn keeps the agent's outbound connections to its hubs.
//
// The agent always dials out; it never listens. It connects to every listed
// hub at the same time and sends each one the same reports, so every hub
// has the live state on its own and a hub that is down affects no other.
// Each hub's certificate is pinned by SHA-256 fingerprint, so no
// certificate authority is needed.
package hubconn

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
	"ops/agent/internal/executor"
	"ops/agent/internal/hostreport"
	"ops/agent/internal/metrics"
	"ops/agent/internal/ondemand"
	"ops/agent/internal/snapshot"
)

const (
	path              = "/agent/v1/connect"
	heartbeatInterval = 30 * time.Second
	fullResendEvery   = 5 * time.Minute
)

// MetricsSource produces host metrics on demand.
type MetricsSource interface {
	Enabled() bool
	Collect(ctx context.Context) metrics.Metrics
}

// Outage is a period when this agent could not reach one hub, as seen from
// the node. LocalNetwork is the worst state seen: "down" if the node had
// lost its own link or default route at any check.
type Outage struct {
	Start        float64 `json:"start"`
	End          float64 `json:"end"`
	LocalNetwork string  `json:"local_network"`
}

const (
	minOutage  = 10 * time.Second // shorter blips are not worth reporting
	maxOutages = 50
)

// Source produces snapshots on demand.
type Source interface {
	Collect(ctx context.Context) snapshot.Snapshot
}

type Agent struct {
	Config  *config.Config
	Source  Source
	Version string
	Log     *slog.Logger

	// Metrics is optional; nil or disabled sends no metrics.
	Metrics MetricsSource
	// NetCheck reports the node's own network state ("up", "down" or
	// "unknown") while a hub is unreachable. Optional.
	NetCheck func() string
	// HostReport reads the host report (failed logins, updates, firewall)
	// when the agent runs directly on the host. Optional; it runs every
	// HostReportEvery (6 hours by default) and is sent to every hub.
	HostReport      func(ctx context.Context) hostreport.Report
	HostReportEvery time.Duration
	// OnDemand answers a hub's requests for the image list and a
	// container's log tail. Optional; nil answers that they aren't
	// available.
	OnDemand *ondemand.Reader

	// Backoff limits; zero values use sensible defaults.
	MinBackoff, MaxBackoff time.Duration

	once  sync.Once
	cache *shared
}

// link is the agent's record of one hub: when it became unreachable, and
// the outages still to report to it.
type link struct {
	offlineSince time.Time
	offlineNet   string
	pending      []Outage
}

func worse(a, b string) string {
	rank := map[string]int{"": 0, "unknown": 1, "up": 2, "down": 3}
	if rank[b] > rank[a] {
		return b
	}
	return a
}

// markOffline starts or extends the current outage.
func (l *link) markOffline(now time.Time, netCheck func() string) {
	if l.offlineSince.IsZero() {
		l.offlineSince = now
		l.offlineNet = ""
	}
	if netCheck != nil {
		l.offlineNet = worse(l.offlineNet, netCheck())
	}
}

// markOnline closes the current outage, if any, and queues it for the hub.
func (l *link) markOnline(now time.Time) {
	if l.offlineSince.IsZero() {
		return
	}
	if now.Sub(l.offlineSince) >= minOutage {
		state := l.offlineNet
		if state == "" {
			state = "unknown"
		}
		l.pending = append(l.pending, Outage{
			Start: float64(l.offlineSince.UnixMilli()) / 1000,
			End:   float64(now.UnixMilli()) / 1000, LocalNetwork: state,
		})
		if len(l.pending) > maxOutages {
			l.pending = l.pending[len(l.pending)-maxOutages:]
		}
	}
	l.offlineSince = time.Time{}
}

// shared reads Docker and the metrics sources once for all hubs: a reading
// is reused for a short while, so two hubs asking at nearly the same time
// cost one read.
type shared struct {
	source     Source
	metrics    MetricsSource
	snapTTL    time.Duration
	metricsTTL time.Duration

	mu        sync.Mutex
	snap      snapshot.Snapshot
	snapAt    time.Time
	reading   metrics.Metrics
	readingAt time.Time
	live      metrics.Metrics // quick readings for live tiles
	liveAt    time.Time

	report *hostreport.Report // latest host report, nil until read
}

func (s *shared) hostReport() *hostreport.Report {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.report
}

func (s *shared) setHostReport(r hostreport.Report) {
	s.mu.Lock()
	s.report = &r
	s.mu.Unlock()
}

func (s *shared) snapshot(ctx context.Context) snapshot.Snapshot {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.snapAt.IsZero() || time.Since(s.snapAt) >= s.snapTTL {
		s.snap, s.snapAt = s.source.Collect(ctx), time.Now()
	}
	return s.snap
}

// collectLive takes a quick reading for live tiles. Readings are shared
// between hubs for a second, so two dashboards don't double the work.
func (s *shared) collectLive(ctx context.Context) metrics.Metrics {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.liveAt.IsZero() || time.Since(s.liveAt) >= liveShare {
		s.live, s.liveAt = s.metrics.Collect(ctx), time.Now()
	}
	m := s.live
	m.Type = "live_metrics"
	return m
}

func (s *shared) collectMetrics(ctx context.Context) metrics.Metrics {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.readingAt.IsZero() || time.Since(s.readingAt) >= s.metricsTTL {
		s.reading, s.readingAt = s.metrics.Collect(ctx), time.Now()
	}
	return s.reading
}

func (a *Agent) shared() *shared {
	a.once.Do(func() {
		every := a.Config.MetricsInterval
		if every <= 0 {
			every = 30 * time.Second
		}
		a.cache = &shared{
			source: a.Source, metrics: a.Metrics,
			snapTTL:    min(a.Config.Interval/2, 5*time.Second),
			metricsTTL: min(every/2, 10*time.Second),
		}
	})
	return a.cache
}

type welcome struct {
	Type     string `json:"type"`
	HubName  string `json:"hub_name"`
	Role     string `json:"role"`
	Term     int64  `json:"term"`
	Interval int    `json:"interval"`
}

// VerifyFingerprint returns a tls.Config check that accepts only a peer
// certificate whose SHA-256 fingerprint matches.
func VerifyFingerprint(want string) func(tls.ConnectionState) error {
	return func(cs tls.ConnectionState) error {
		if len(cs.PeerCertificates) == 0 {
			return errors.New("hub presented no certificate")
		}
		sum := sha256.Sum256(cs.PeerCertificates[0].Raw)
		got := "sha256:" + hex.EncodeToString(sum[:])
		if got != want {
			return fmt.Errorf("hub certificate fingerprint %s does not match the pinned %s", got, want)
		}
		return nil
	}
}

func httpClient(h config.Hub) *http.Client {
	transport := &http.Transport{Proxy: nil, ForceAttemptHTTP2: false}
	if h.Fingerprint != "" {
		transport.TLSClientConfig = &tls.Config{
			MinVersion: tls.VersionTLS12,
			// Chain and hostname checks are replaced by the fingerprint pin,
			// which VerifyConnection enforces on every handshake.
			InsecureSkipVerify: true, //nolint:gosec
			VerifyConnection:   VerifyFingerprint(h.Fingerprint),
		}
	}
	return &http.Client{Transport: transport, Timeout: 0}
}

// Run keeps a connection to every hub until ctx is cancelled.
func (a *Agent) Run(ctx context.Context) {
	var wg sync.WaitGroup
	if a.HostReport != nil {
		every := a.HostReportEvery
		if every <= 0 {
			every = 6 * time.Hour
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			data := a.shared()
			for {
				data.setHostReport(a.HostReport(ctx))
				select {
				case <-ctx.Done():
					return
				case <-time.After(every):
				}
			}
		}()
	}
	for _, h := range a.Config.Hubs {
		wg.Add(1)
		go func(h config.Hub) {
			defer wg.Done()
			a.runHub(ctx, h)
		}(h)
	}
	wg.Wait()
}

// runHub connects to one hub, reconnecting with backoff, independently of
// the other hubs.
func (a *Agent) runHub(ctx context.Context, h config.Hub) {
	minB, maxB := a.MinBackoff, a.MaxBackoff
	if minB == 0 {
		minB = 2 * time.Second
	}
	if maxB == 0 {
		maxB = 60 * time.Second
	}
	l := &link{}
	backoff := minB
	for ctx.Err() == nil {
		started := time.Now()
		err := a.session(ctx, h, l)
		if ctx.Err() != nil {
			return
		}
		l.markOffline(time.Now(), a.NetCheck)
		a.Log.Warn("hub connection ended", "hub", h.URL, "error", err)
		if time.Since(started) > time.Minute {
			backoff = minB
		}
		wait := backoff/2 + rand.N(backoff/2+1)
		a.Log.Info("retrying hub", "hub", h.URL, "in", wait.Round(time.Millisecond))
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		backoff = min(backoff*2, maxB)
	}
}

func (a *Agent) session(ctx context.Context, h config.Hub, l *link) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	data := a.shared()
	dialCtx, dialCancel := context.WithTimeout(ctx, 15*time.Second)
	conn, _, err := websocket.Dial(dialCtx, h.URL+path, &websocket.DialOptions{
		HTTPClient: httpClient(h),
		HTTPHeader: http.Header{"Authorization": []string{"Bearer " + a.Config.Key}},
	})
	dialCancel()
	if err != nil {
		return fmt.Errorf("dial: %w", err)
	}
	defer func() { _ = conn.CloseNow() }()
	conn.SetReadLimit(1 << 20)

	var w welcome
	readCtx, readCancel := context.WithTimeout(ctx, 15*time.Second)
	err = wsjson.Read(readCtx, conn, &w)
	readCancel()
	if err != nil {
		return fmt.Errorf("waiting for welcome: %w", err)
	}
	if w.Type != "welcome" {
		return fmt.Errorf("unexpected first message %q", w.Type)
	}
	a.Log.Info("connected to hub", "hub", h.URL, "name", w.HubName, "role", w.Role, "term", w.Term)
	l.markOnline(time.Now())

	interval := a.Config.Interval
	if w.Interval >= 2 && w.Interval <= 3600 && a.Config.Interval == 10*time.Second {
		interval = time.Duration(w.Interval) * time.Second
	}

	send := func(v any) error {
		wctx, wcancel := context.WithTimeout(ctx, 15*time.Second)
		defer wcancel()
		return wsjson.Write(wctx, conn, v)
	}

	// Reader: keeps the connection's control frames flowing, notices when
	// the hub goes away, and carries signed commands to the executor.
	readErr := make(chan error, 1)
	liveReqs := make(chan liveRequest, 1)
	if a.Metrics != nil && a.Metrics.Enabled() {
		go a.liveLoop(ctx, data, liveReqs, send)
	}
	go func() {
		for {
			var msg hubMessage
			if err := wsjson.Read(ctx, conn, &msg); err != nil {
				readErr <- err
				return
			}
			switch msg.Type {
			case "exec":
				go a.relay(ctx, msg, send)
			case "images":
				go a.answerImages(ctx, msg, send)
			case "logs":
				go a.answerLogs(ctx, data, msg, send)
			case "live":
				if r, ok := clampLive(msg); ok {
					select {
					case liveReqs <- r:
					default: // one is already waiting
					}
				}
			default:
				a.Log.Debug("message from hub", "type", msg.Type)
			}
		}
	}()

	if err := send(map[string]any{
		"type": "hello", "agent_version": a.Version,
		"node_name": a.Config.NodeName, "address": a.Config.Address,
		"executor": a.Config.ExecutorSocket != "",
		"images":   a.OnDemand != nil && a.OnDemand.Docker != nil,
		"logs":     a.OnDemand != nil && a.OnDemand.Docker != nil && a.OnDemand.LogsOn,
	}); err != nil {
		return fmt.Errorf("hello: %w", err)
	}
	if len(l.pending) > 0 {
		if err := send(map[string]any{"type": "outage_report", "outages": l.pending}); err != nil {
			return fmt.Errorf("outage report: %w", err)
		}
		l.pending = nil
	}

	var metricsTick <-chan time.Time
	sendMetrics := func() error { return nil }
	if a.Metrics != nil && a.Metrics.Enabled() {
		every := a.Config.MetricsInterval
		if every <= 0 {
			every = 30 * time.Second
		}
		mt := time.NewTicker(every)
		defer mt.Stop()
		metricsTick = mt.C
		sendMetrics = func() error {
			m := data.collectMetrics(ctx)
			if err := send(m); err != nil {
				return fmt.Errorf("metrics: %w", err)
			}
			return nil
		}
		if err := sendMetrics(); err != nil {
			return err
		}
	}

	var lastFP string
	var lastFull, lastSent time.Time
	var lastReport float64
	tick := time.NewTicker(interval)
	defer tick.Stop()
	for {
		snap := data.snapshot(ctx)
		fp := snapshot.Fingerprint(snap)
		now := time.Now()
		switch {
		case fp != lastFP || now.Sub(lastFull) >= fullResendEvery:
			if err := send(snap); err != nil {
				return fmt.Errorf("snapshot: %w", err)
			}
			lastFP, lastFull, lastSent = fp, now, now
		case now.Sub(lastSent) >= heartbeatInterval:
			if err := send(map[string]string{"type": "heartbeat"}); err != nil {
				return fmt.Errorf("heartbeat: %w", err)
			}
			lastSent = now
		}
		if r := data.hostReport(); r != nil && r.CollectedAt != lastReport {
			if err := send(map[string]any{"type": "host_report", "report": r}); err != nil {
				return fmt.Errorf("host report: %w", err)
			}
			lastReport = r.CollectedAt
		}
		if err := a.wait(ctx, conn, readErr, metricsTick, tick.C, sendMetrics); err != nil {
			return err
		}
	}
}

// wait blocks until the next snapshot is due, sending metrics as they fall
// due in the meantime.
func (a *Agent) wait(ctx context.Context, conn *websocket.Conn, readErr <-chan error,
	metricsTick, snapshotTick <-chan time.Time, sendMetrics func() error) error {
	for {
		select {
		case <-ctx.Done():
			conn.Close(websocket.StatusGoingAway, "agent stopping")
			return ctx.Err()
		case err := <-readErr:
			return fmt.Errorf("read: %w", err)
		case <-metricsTick:
			if err := sendMetrics(); err != nil {
				return err
			}
		case <-snapshotTick:
			return nil
		}
	}
}

// hubMessage is a message from a hub: "exec" carries a signed envelope for
// the executor; "live" asks for quick readings every Every seconds for the
// next For seconds (a dashboard is open), and is renewed while it stays
// open.
//
// "images" asks for the node's image list and "logs" for the last Lines
// lines of one Container's log; both are answered once and kept nowhere.
type hubMessage struct {
	Type      string          `json:"type"`
	Request   string          `json:"request"`
	Envelope  json.RawMessage `json:"envelope"`
	Every     float64         `json:"every"`
	For       float64         `json:"for"`
	Container string          `json:"container"`
	Lines     int             `json:"lines"`
}

// Live readings: how long a reading is shared between hubs, the fastest
// and slowest rate a hub may ask for, and the longest a request lasts.
const (
	liveShare   = time.Second
	liveMin     = time.Second
	liveMax     = 10 * time.Second
	liveMaxSpan = 60 * time.Second
)

type liveRequest struct{ every, span time.Duration }

// liveLoop sends quick readings while a hub keeps asking for them. They
// are read the same way as the regular metrics and never stored here.
func (a *Agent) liveLoop(ctx context.Context, data *shared, reqs <-chan liveRequest, send func(any) error) {
	var until time.Time
	every := 2 * time.Second
	timer := time.NewTimer(time.Hour)
	timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case r := <-reqs:
			wasOff := time.Now().After(until)
			every, until = r.every, time.Now().Add(r.span)
			if wasOff {
				timer.Reset(0)
			}
		case <-timer.C:
			if time.Now().After(until) {
				continue // nobody is watching any more
			}
			if err := send(data.collectLive(ctx)); err != nil {
				return
			}
			timer.Reset(every)
		}
	}
}

func clampLive(msg hubMessage) (liveRequest, bool) {
	if msg.Every <= 0 || msg.For <= 0 {
		return liveRequest{}, false
	}
	every := time.Duration(msg.Every * float64(time.Second))
	span := time.Duration(msg.For * float64(time.Second))
	return liveRequest{every: min(max(every, liveMin), liveMax), span: min(span, liveMaxSpan)}, true
}

// relay hands one signed command to the local executor and returns its
// answer to the hub. The agent can't read secrets or change the command:
// the executor checks the hub's signature itself.
func (a *Agent) relay(ctx context.Context, msg hubMessage, send func(any) error) {
	reply := func(result any) {
		if err := send(map[string]any{"type": "exec_result", "request": msg.Request, "result": result}); err != nil {
			a.Log.Warn("couldn't return a command result to the hub", "request", msg.Request, "error", err)
		}
	}
	if a.Config.ExecutorSocket == "" {
		reply(map[string]string{"status": "refused", "error": "this node has no executor"})
		return
	}
	if len(msg.Envelope) == 0 || len(msg.Envelope) > 32*1024 {
		reply(map[string]string{"status": "refused", "error": "missing or oversized command"})
		return
	}
	cctx, cancel := context.WithTimeout(ctx, executor.CommandTimeout+time.Minute)
	defer cancel()
	raw, err := executor.Send(cctx, a.Config.ExecutorSocket, msg.Envelope)
	if err != nil {
		a.Log.Warn("executor unreachable", "socket", a.Config.ExecutorSocket, "error", err)
		reply(map[string]string{"status": "failed", "error": "the executor on this node isn't answering: " + err.Error()})
		return
	}
	reply(raw)
}

// answerImages sends the node's image list to the hub that asked.
func (a *Agent) answerImages(ctx context.Context, msg hubMessage, send func(any) error) {
	if msg.Request == "" || len(msg.Request) > 64 {
		return
	}
	var result ondemand.Images
	if a.OnDemand == nil {
		result = ondemand.Images{Images: []ondemand.Image{}, Error: "this agent doesn't read images"}
	} else {
		result = a.OnDemand.Images(ctx)
	}
	if err := send(map[string]any{"type": "images_result", "request": msg.Request, "result": result}); err != nil {
		a.Log.Warn("couldn't send the image list to the hub", "error", err)
	}
}

// answerLogs sends the tail of one container's log to the hub that asked.
// Only a container in the agent's own report can be named. The lines are
// never logged or kept here.
func (a *Agent) answerLogs(ctx context.Context, data *shared, msg hubMessage, send func(any) error) {
	if msg.Request == "" || len(msg.Request) > 64 {
		return
	}
	result := ondemand.Logs{Lines: []ondemand.Line{}}
	if a.OnDemand == nil {
		result.Error = "this agent doesn't read container logs"
	} else {
		id := ""
		for _, c := range data.snapshot(ctx).Containers {
			if msg.Container != "" && c.Name == msg.Container {
				id = c.ID
				break
			}
		}
		if id == "" {
			result.Error = "no container with that name on this node"
		} else {
			result = a.OnDemand.Tail(ctx, id, msg.Lines)
		}
	}
	if err := send(map[string]any{"type": "logs_result", "request": msg.Request, "result": result}); err != nil {
		a.Log.Warn("couldn't send a log tail to the hub", "error", err)
	}
}
