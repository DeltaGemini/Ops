// SPDX-License-Identifier: AGPL-3.0-or-later

package snapshot

import (
	"context"
	"sync"
	"testing"
	"time"

	"ops/agent/internal/docker"
)

type statsDocker struct {
	fakeDocker
	mu    sync.Mutex
	calls int
	cpu   uint64
	sys   uint64
	rx    uint64
}

func (f *statsDocker) ContainerStats(_ context.Context, id string) (docker.Stats, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	var s docker.Stats
	s.CPUStats.CPUUsage.TotalUsage = f.cpu
	s.CPUStats.SystemUsage = f.sys
	s.CPUStats.OnlineCPUs = 4
	s.MemoryStats.Usage = 300 << 20
	s.MemoryStats.Limit = 4 << 30
	s.MemoryStats.Stats = map[string]uint64{"inactive_file": 100 << 20}
	s.Networks = map[string]struct {
		RxBytes uint64 `json:"rx_bytes"`
		TxBytes uint64 `json:"tx_bytes"`
	}{"eth0": {RxBytes: f.rx, TxBytes: 0}}
	return s, nil
}

func TestStatsRatesFromOwnSamples(t *testing.T) {
	d := &statsDocker{fakeDocker: fakeDocker{containers: []docker.Container{
		{ID: "aaaaaaaaaaaaaaaa", Names: []string{"/app"}, State: "running"},
		{ID: "bbbbbbbbbbbbbbbb", Names: []string{"/off"}, State: "exited"},
	}}}
	now := time.Unix(1000, 0)
	c := &Collector{Docker: d, HostRoot: t.TempDir(), Now: func() time.Time { return now }}

	s := c.Collect(context.Background())
	app := s.Containers[0]
	if app.Stats == nil || app.Stats.MemUsed != 200<<20 || app.Stats.CPU != nil || app.Stats.RxRate != nil {
		t.Fatalf("first sample: %+v", app.Stats)
	}
	if s.Containers[1].Stats != nil || d.calls != 1 {
		t.Fatalf("stopped containers aren't read: %+v, %d calls", s.Containers[1].Stats, d.calls)
	}

	// Not due yet: no new reads, same numbers.
	now = now.Add(10 * time.Second)
	c.Collect(context.Background())
	if d.calls != 1 {
		t.Fatalf("read again too soon: %d calls", d.calls)
	}

	// 30 s later: a quarter of all four CPUs (one core) and 3 kB/s in.
	now = now.Add(20 * time.Second)
	d.cpu, d.sys, d.rx = 30e9, 120e9, 90_000
	s = c.Collect(context.Background())
	st := s.Containers[0].Stats
	if st == nil || st.CPU == nil || *st.CPU != 100 || st.RxRate == nil || *st.RxRate != 3000 {
		t.Fatalf("second sample: %+v", st)
	}
	if Fingerprint(s) != Fingerprint(c.Collect(context.Background())) {
		t.Fatal("resource use changes the fingerprint")
	}
}
