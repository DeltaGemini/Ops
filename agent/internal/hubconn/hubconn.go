// SPDX-License-Identifier: AGPL-3.0-or-later

// Package hubconn keeps the agent's outbound connection to a hub.
//
// The agent always dials out; it never listens. Hubs are tried in order
// (primary first). Each hub's certificate is pinned by SHA-256 fingerprint,
// so no certificate authority is needed.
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
	"net/http"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"

	"ops/agent/internal/config"
	"ops/agent/internal/snapshot"
)

const (
	path              = "/agent/v1/connect"
	heartbeatInterval = 30 * time.Second
	fullResendEvery   = 5 * time.Minute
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

	// Backoff limits; zero values use sensible defaults.
	MinBackoff, MaxBackoff time.Duration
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
		for _, h := range a.Config.Hubs {
			started := time.Now()
			err := a.session(ctx, h)
			if ctx.Err() != nil {
				return
			}
			a.Log.Warn("hub connection ended", "hub", h.URL, "error", err)
			if time.Since(started) > time.Minute {
				backoff = minB
			}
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

func (a *Agent) session(ctx context.Context, h config.Hub) error {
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
		select {
		case <-ctx.Done():
			conn.Close(websocket.StatusGoingAway, "agent stopping")
			return ctx.Err()
		case err := <-readErr:
			return fmt.Errorf("read: %w", err)
		case <-tick.C:
		}
	}
}
