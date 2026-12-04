// SPDX-License-Identifier: AGPL-3.0-or-later

// Package portscan checks which TCP ports of a node answer, from another
// machine on the same network: what a device on the LAN can actually
// reach, whatever the node's firewall rules say.
//
// It only completes a TCP handshake and closes the connection: nothing is
// sent, nothing is read. It refuses anything but a private IPv4 address,
// so it can't be pointed at the internet.
package portscan

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"sort"
	"strconv"
	"sync"
	"syscall"
	"time"
)

// Job is one address to scan, as the hub hands it out.
type Job struct {
	ID      string `json:"id"` // the node's name
	Address string `json:"address"`
}

// Result is what the worker reports.
type Result struct {
	ID       string  `json:"id"`
	Address  string  `json:"address"`
	OK       bool    `json:"ok"`
	Error    string  `json:"error,omitempty"`
	Open     []int   `json:"open"`
	Closed   int     `json:"closed"`   // refused: nothing listens, nothing filters
	Filtered int     `json:"filtered"` // no answer: a firewall drops it
	Seconds  float64 `json:"seconds"`
}

// Dialer opens a TCP connection; tests replace it.
type Dialer func(ctx context.Context, address string) (net.Conn, error)

type Scanner struct {
	Dial        Dialer
	Timeout     time.Duration // per port
	Concurrency int
	First, Last int // port range, 1 to 65535 by default
}

// Allowed reports whether an address may be scanned: a private IPv4
// address, never loopback, link-local, multicast or public.
func Allowed(address string) bool {
	a, err := netip.ParseAddr(address)
	return err == nil && a.Is4() && a.IsPrivate()
}

const maxOpen = 1024

func (s *Scanner) Scan(ctx context.Context, job Job) Result {
	res := Result{ID: job.ID, Address: job.Address, Open: []int{}}
	if !Allowed(job.Address) {
		res.Error = "the hub sent an address this worker won't scan (only private IPv4 addresses)"
		return res
	}
	timeout := s.Timeout
	if timeout <= 0 {
		timeout = 1500 * time.Millisecond
	}
	workers := s.Concurrency
	if workers <= 0 {
		workers = 256
	}
	first, last := s.First, s.Last
	if first <= 0 {
		first = 1
	}
	if last <= 0 || last > 65535 {
		last = 65535
	}
	dial := s.Dial
	if dial == nil {
		d := &net.Dialer{}
		dial = func(ctx context.Context, address string) (net.Conn, error) {
			return d.DialContext(ctx, "tcp4", address)
		}
	}
	start := time.Now()
	ports := make(chan int)
	var mu sync.Mutex
	var unreachable int
	var wg sync.WaitGroup
	for range workers {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for p := range ports {
				pctx, cancel := context.WithTimeout(ctx, timeout)
				conn, err := dial(pctx, net.JoinHostPort(job.Address, strconv.Itoa(p)))
				cancel()
				mu.Lock()
				switch {
				case err == nil:
					conn.Close()
					res.Open = append(res.Open, p)
				case errors.Is(err, syscall.ECONNREFUSED):
					res.Closed++
				case errors.Is(err, syscall.EHOSTUNREACH) || errors.Is(err, syscall.ENETUNREACH):
					unreachable++
				default:
					res.Filtered++
				}
				mu.Unlock()
			}
		}()
	}
feed:
	for p := first; p <= last; p++ {
		select {
		case ports <- p:
		case <-ctx.Done():
			break feed
		}
	}
	close(ports)
	wg.Wait()
	res.Seconds = time.Since(start).Round(100 * time.Millisecond).Seconds()
	total := last - first + 1
	switch {
	case ctx.Err() != nil:
		res.Error = "the scan was interrupted"
	case unreachable > total/2:
		res.Error = "the node didn't answer (host unreachable): it may be offline"
	case len(res.Open) == 0 && res.Closed == 0:
		res.Error = "no port answered at all: the node is offline or drops everything from the worker"
	default:
		res.OK = true
	}
	sort.Ints(res.Open)
	if len(res.Open) > maxOpen {
		res.Open = res.Open[:maxOpen]
	}
	return res
}
