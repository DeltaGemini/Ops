// SPDX-License-Identifier: AGPL-3.0-or-later

// Package hubconn keeps the agent's outbound connection to a hub.
//
// The agent always dials out; it never listens. Hubs are tried in order
// (primary first). While connected to a later hub (the standby), the agent
// checks the earlier ones every minute and moves back as soon as one
// answers. Each hub's certificate is pinned by SHA-256 fingerprint, so no
// certificate authority is needed.
package hubconn

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net"
	"net/http"
	"net/url"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
	"ops/agent/internal/metrics"
	"ops/agent/internal/snapshot"
)

const (
	path              = "/agent/v1/connect"
	heartbeatInterval = 30 * time.Second
	fullResendEvery   = 5 * time.Minute
	returnCheckEvery  = 60 * time.Second
)

// errReturn ends a session on a later hub because an earlier one answers.
var errReturn = errors.New("an earlier hub is reachable again")

// MetricsSource produces host metrics on demand.
type MetricsSource interface {
	Enabled() bool
	Collect(ctx context.Context) metrics.Metrics
}

// Outage is a period when this agent could not reach any hub, as seen from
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
	// "unknown") while no hub is reachable. Optional.
	NetCheck func() string

	// Backoff limits; zero values use sensible defaults.
	MinBackoff, MaxBackoff time.Duration
	// How often to check earlier hubs while on a later one; zero means 60 s.
	ReturnCheck time.Duration

	// Outage tracking, touched only by Run's goroutine and the session it
	// runs.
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
func (a *Agent) markOffline(now time.Time) {
	if a.offlineSince.IsZero() {
		a.offlineSince = now
		a.offlineNet = ""
	}
	if a.NetCheck != nil {
		a.offlineNet = worse(a.offlineNet, a.NetCheck())
	}
}

// markOnline closes the current outage, if any, and queues it for the hub.
func (a *Agent) markOnline(now time.Time) {
	if a.offlineSince.IsZero() {
		return
	}
	if now.Sub(a.offlineSince) >= minOutage {
		state := a.offlineNet
		if state == "" {
			state = "unknown"
		}
		a.pending = append(a.pending, Outage{
			Start: float64(a.offlineSince.UnixMilli()) / 1000,
			End:   float64(now.UnixMilli()) / 1000, LocalNetwork: state,
		})
		if len(a.pending) > maxOutages {
			a.pending = a.pending[len(a.pending)-maxOutages:]
		}
	}
	a.offlineSince = time.Time{}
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

// Run connects to the hubs until ctx is cancelled.
func (a *Agent) Run(ctx context.Context) {
	minB, maxB := a.MinBackoff, a.MaxBackoff
	if minB == 0 {
		minB = 2 * time.Second
	}
	if maxB == 0 {
		maxB = 60 * time.Second
	}
	backoff := minB
	for ctx.Err() == nil {
		returning := false
		for i, h := range a.Config.Hubs {
			started := time.Now()
			err := a.session(ctx, h, a.Config.Hubs[:i])
			if ctx.Err() != nil {
				return
			}
			if errors.Is(err, errReturn) {
				a.Log.Info("moving back to an earlier hub", "from", h.URL)
				returning = true
				break
			}
			a.markOffline(time.Now())
			a.Log.Warn("hub connection ended", "hub", h.URL, "error", err)
			if time.Since(started) > time.Minute {
				backoff = minB
			}
		}
		if returning {
			backoff = minB
			continue
		}
		wait := backoff/2 + rand.N(backoff/2+1)
		a.Log.Info("retrying hubs", "in", wait.Round(time.Millisecond))
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		backoff = min(backoff*2, maxB)
	}
}

// reachable reports whether a hub completes a TLS handshake with its pinned
// certificate. Nothing is sent, so the agent key stays with the agent.
func reachable(ctx context.Context, h config.Hub) bool {
	u, err := url.Parse(h.URL)
	if err != nil || u.Host == "" {
		return false
	}
	host := u.Host
	if u.Port() == "" {
		host = net.JoinHostPort(u.Hostname(), "443")
	}
	cfg := &tls.Config{MinVersion: tls.VersionTLS12}
	if h.Fingerprint != "" {
		cfg.InsecureSkipVerify = true //nolint:gosec // replaced by the fingerprint pin
		cfg.VerifyConnection = VerifyFingerprint(h.Fingerprint)
	}
	d := tls.Dialer{NetDialer: &net.Dialer{Timeout: 5 * time.Second}, Config: cfg}
	dctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	conn, err := d.DialContext(dctx, "tcp", host)
	if err != nil {
		return false
	}
	conn.Close()
	return true
}

// watchEarlier checks the earlier hubs until one answers, then reports it.
func (a *Agent) watchEarlier(ctx context.Context, earlier []config.Hub, found chan<- struct{}) {
	every := a.ReturnCheck
	if every <= 0 {
		every = returnCheckEvery
	}
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			for _, h := range earlier {
				if reachable(ctx, h) {
					select {
					case found <- struct{}{}:
					default:
					}
					return
				}
			}
		}
	}
}

func (a *Agent) session(ctx context.Context, h config.Hub, earlier []config.Hub) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	dialCtx, dialCancel := context.WithTimeout(ctx, 15*time.Second)
	conn, _, err := websocket.Dial(dialCtx, h.URL+path, &websocket.DialOptions{
		HTTPClient: httpClient(h),
		HTTPHeader: http.Header{"Authorization": []string{"Bearer " + a.Config.Key}},
	})
	dialCancel()
	if err != nil {
		return fmt.Errorf("dial: %w", err)
	}
	defer conn.CloseNow()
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
	a.markOnline(time.Now())

	backAgain := make(chan struct{}, 1)
	if len(earlier) > 0 {
		go a.watchEarlier(ctx, earlier, backAgain)
	}

	interval := a.Config.Interval
	if w.Interval >= 2 && w.Interval <= 3600 && a.Config.Interval == 10*time.Second {
		interval = time.Duration(w.Interval) * time.Second
	}

	// Reader: keeps the connection's control frames flowing and notices
	// when the hub goes away. Hub commands arrive here in later versions.
	readErr := make(chan error, 1)
	go func() {
		for {
			var msg map[string]any
			if err := wsjson.Read(ctx, conn, &msg); err != nil {
				readErr <- err
				return
			}
			a.Log.Debug("message from hub", "type", msg["type"])
		}
	}()

	send := func(v any) error {
		wctx, wcancel := context.WithTimeout(ctx, 15*time.Second)
		defer wcancel()
		return wsjson.Write(wctx, conn, v)
	}

	if err := send(map[string]string{
		"type": "hello", "agent_version": a.Version,
		"node_name": a.Config.NodeName, "address": a.Config.Address,
	}); err != nil {
		return fmt.Errorf("hello: %w", err)
	}
	if len(a.pending) > 0 {
		if err := send(map[string]any{"type": "outage_report", "outages": a.pending}); err != nil {
			return fmt.Errorf("outage report: %w", err)
		}
		a.pending = nil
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
			m := a.Metrics.Collect(ctx)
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
	tick := time.NewTicker(interval)
	defer tick.Stop()
	for {
		snap := a.Source.Collect(ctx)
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
		if err := a.wait(ctx, conn, readErr, backAgain, metricsTick, tick.C, sendMetrics); err != nil {
			return err
		}
	}
}

// wait blocks until the next snapshot is due, sending metrics as they fall
// due in the meantime.
func (a *Agent) wait(ctx context.Context, conn *websocket.Conn, readErr <-chan error, backAgain <-chan struct{},
	metricsTick, snapshotTick <-chan time.Time, sendMetrics func() error) error {
	for {
		select {
		case <-ctx.Done():
			conn.Close(websocket.StatusGoingAway, "agent stopping")
			return ctx.Err()
		case <-backAgain:
			conn.Close(websocket.StatusNormalClosure, "moving back to an earlier hub")
			return errReturn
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
