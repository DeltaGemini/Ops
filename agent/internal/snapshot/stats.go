// SPDX-License-Identifier: AGPL-3.0-or-later

package snapshot

import (
	"context"
	"sync"
	"time"

	"ops/agent/internal/docker"
)

// StatsReader is optional: a Docker client that can read a container's
// resource statistics.
type StatsReader interface {
	ContainerStats(ctx context.Context, id string) (docker.Stats, error)
}

// Stats is a running container's resource use. CPU and network rates are
// worked out between two of the agent's own samples, so they are missing
// until the second one.
type Stats struct {
	// CPU use in percent of one core (200 is two cores fully busy).
	CPU *float64 `json:"cpu,omitempty"`
	// Memory in use, without the page cache the kernel can drop (bytes).
	MemUsed  uint64 `json:"mem_used"`
	MemLimit uint64 `json:"mem_limit,omitempty"`
	// Network received and sent, bytes per second.
	RxRate *float64 `json:"rx_rate,omitempty"`
	TxRate *float64 `json:"tx_rate,omitempty"`
}

const (
	// Statistics are read every 30 seconds, a few containers at a time, so
	// a small node isn't kept busy by them.
	statsInterval    = 30 * time.Second
	statsConcurrency = 4
	statsTimeout     = 5 * time.Second
)

type statsSample struct {
	at        time.Time
	cpuTotal  uint64
	cpuSystem uint64
	cpus      int
	rx, tx    uint64
	stats     *Stats
}

func sample(in docker.Stats, at time.Time) statsSample {
	s := statsSample{at: at, cpuTotal: in.CPUStats.CPUUsage.TotalUsage, cpuSystem: in.CPUStats.SystemUsage,
		cpus: in.CPUStats.OnlineCPUs}
	for _, n := range in.Networks {
		s.rx += n.RxBytes
		s.tx += n.TxBytes
	}
	return s
}

// memUsed is usage minus the inactive page cache, as `docker stats` shows
// it: "inactive_file" on cgroup v2, "total_inactive_file" on v1.
func memUsed(in docker.Stats) uint64 {
	m := in.MemoryStats
	cache, ok := m.Stats["inactive_file"]
	if !ok {
		cache = m.Stats["total_inactive_file"]
	}
	if cache > m.Usage {
		return 0
	}
	return m.Usage - cache
}

// rates fills in what needs a previous sample.
func rates(prev *statsSample, cur statsSample, out *Stats) {
	if prev == nil || !cur.at.After(prev.at) {
		return
	}
	if cur.cpuTotal >= prev.cpuTotal {
		used := float64(cur.cpuTotal - prev.cpuTotal)
		var pct float64
		if cur.cpuSystem > prev.cpuSystem && cur.cpus > 0 {
			pct = used / float64(cur.cpuSystem-prev.cpuSystem) * float64(cur.cpus) * 100
		} else {
			pct = used / float64(cur.at.Sub(prev.at).Nanoseconds()) * 100
		}
		pct = float64(int64(pct*10+0.5)) / 10
		out.CPU = &pct
	}
	secs := cur.at.Sub(prev.at).Seconds()
	// Counters restart with the container's network namespace.
	if cur.rx >= prev.rx && cur.tx >= prev.tx {
		rx, tx := float64(cur.rx-prev.rx)/secs, float64(cur.tx-prev.tx)/secs
		out.RxRate, out.TxRate = &rx, &tx
	}
}

// refreshStats reads statistics for the running containers when they are
// due, and returns each one's latest by full container ID.
func (c *Collector) refreshStats(ctx context.Context, running []string, now time.Time) map[string]*Stats {
	reader, ok := c.Docker.(StatsReader)
	if !ok {
		return nil
	}
	if c.stats == nil {
		c.stats = map[string]statsSample{}
	}
	if !c.statsAt.IsZero() && now.Sub(c.statsAt) < statsInterval {
		return c.latestStats(running)
	}
	c.statsAt = now
	var (
		mu  sync.Mutex
		wg  sync.WaitGroup
		sem = make(chan struct{}, statsConcurrency)
	)
	for _, id := range running {
		wg.Add(1)
		go func(id string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			cctx, cancel := context.WithTimeout(ctx, statsTimeout)
			defer cancel()
			in, err := reader.ContainerStats(cctx, id)
			mu.Lock()
			defer mu.Unlock()
			if err != nil {
				// Show nothing rather than numbers that are going stale.
				delete(c.stats, id)
				return
			}
			cur := sample(in, now)
			out := &Stats{MemUsed: memUsed(in), MemLimit: in.MemoryStats.Limit}
			if prev, ok := c.stats[id]; ok {
				rates(&prev, cur, out)
			}
			cur.stats = out
			c.stats[id] = cur
		}(id)
	}
	wg.Wait()
	live := map[string]bool{}
	for _, id := range running {
		live[id] = true
	}
	for id := range c.stats {
		if !live[id] {
			delete(c.stats, id)
		}
	}
	return c.latestStats(running)
}

func (c *Collector) latestStats(running []string) map[string]*Stats {
	out := map[string]*Stats{}
	for _, id := range running {
		if s, ok := c.stats[id]; ok && s.stats != nil {
			out[id] = s.stats
		}
	}
	return out
}
