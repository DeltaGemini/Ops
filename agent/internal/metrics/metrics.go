// SPDX-License-Identifier: AGPL-3.0-or-later

// Package metrics collects host metrics for the hub's charts.
//
// Metrics come from adapters: Glances (if it runs on the node) and custom
// HTTP sources that return JSON, such as a fan controller. Every request is
// a GET to an address the node's owner configured; nothing is changed.
package metrics

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"strings"
	"time"
)

// Reading is one sensor value. Max is the sensor's own critical point or
// rated maximum when known, otherwise 0.
type Reading struct {
	Label string  `json:"label"`
	Value float64 `json:"value"`
	Unit  string  `json:"unit"` // "C" for temperatures, "rpm" or "%" for fans
	Max   float64 `json:"max,omitempty"`
}

type Disk struct {
	Mount   string  `json:"mount"`
	Device  string  `json:"device"`
	FSType  string  `json:"fs_type"`
	Total   uint64  `json:"total"`
	Used    uint64  `json:"used"`
	Percent float64 `json:"percent"`
}

type Metrics struct {
	Type        string    `json:"type"`
	CollectedAt float64   `json:"collected_at"`
	Sources     []string  `json:"sources"`
	CPU         *float64  `json:"cpu,omitempty"` // percent of all cores
	MemPercent  *float64  `json:"mem_percent,omitempty"`
	MemTotal    uint64    `json:"mem_total,omitempty"`
	MemUsed     uint64    `json:"mem_used,omitempty"`
	Load1       *float64  `json:"load1,omitempty"`
	Temps       []Reading `json:"temps"`
	Fans        []Reading `json:"fans"`
	Disks       []Disk    `json:"disks"`
	Errors      []string  `json:"errors,omitempty"`
}

// Adapter adds what it can see to m. An error is reported to the hub but
// never stops other adapters.
type Adapter interface {
	Name() string
	Collect(ctx context.Context, m *Metrics) error
}

type Collector struct {
	Adapters []Adapter
	Now      func() time.Time
}

func (c *Collector) Enabled() bool { return len(c.Adapters) > 0 }

func (c *Collector) Collect(ctx context.Context) Metrics {
	now := time.Now
	if c.Now != nil {
		now = c.Now
	}
	m := Metrics{
		Type:        "metrics",
		CollectedAt: float64(now().UnixMilli()) / 1000,
		Sources:     []string{},
		Temps:       []Reading{},
		Fans:        []Reading{},
		Disks:       []Disk{},
	}
	for _, a := range c.Adapters {
		actx, cancel := context.WithTimeout(ctx, 8*time.Second)
		err := a.Collect(actx, &m)
		cancel()
		if err != nil {
			m.Errors = append(m.Errors, truncate(a.Name()+": "+err.Error(), 200))
			continue
		}
		m.Sources = append(m.Sources, a.Name())
	}
	return m
}

const maxBody = 1 << 20

var client = &http.Client{
	Timeout: 5 * time.Second,
	// Metrics sources are local; never follow a redirect somewhere else.
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	Transport:     &http.Transport{Proxy: nil},
}

// getJSON fetches url with GET and decodes the JSON body into v.
func getJSON(ctx context.Context, url string, v any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		return errors.New(strings.ReplaceAll(err.Error(), url, "source"))
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, maxBody))
		return &statusError{resp.StatusCode}
	}
	return json.NewDecoder(io.LimitReader(resp.Body, maxBody)).Decode(v)
}

type statusError struct{ code int }

func (e *statusError) Error() string { return fmt.Sprintf("HTTP %d", e.code) }

func finite(v float64) bool { return !math.IsNaN(v) && !math.IsInf(v, 0) }

func ptr(v float64) *float64 { return &v }

func round(v float64, places int) float64 {
	p := math.Pow(10, float64(places))
	return math.Round(v*p) / p
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}
