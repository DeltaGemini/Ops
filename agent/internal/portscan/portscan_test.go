// SPDX-License-Identifier: AGPL-3.0-or-later

package portscan

import (
	"context"
	"net"
	"reflect"
	"strconv"
	"syscall"
	"testing"
)

type timeoutErr struct{}

func (timeoutErr) Error() string   { return "i/o timeout" }
func (timeoutErr) Timeout() bool   { return true }
func (timeoutErr) Temporary() bool { return true }

func fake(open map[int]bool, filtered func(int) bool) Dialer {
	return func(ctx context.Context, address string) (net.Conn, error) {
		_, p, _ := net.SplitHostPort(address)
		port, _ := strconv.Atoi(p)
		switch {
		case open[port]:
			a, b := net.Pipe()
			b.Close()
			return a, nil
		case filtered(port):
			return nil, &net.OpError{Op: "dial", Err: timeoutErr{}}
		default:
			return nil, &net.OpError{Op: "dial", Err: syscall.ECONNREFUSED}
		}
	}
}

func TestScanClassifiesPorts(t *testing.T) {
	s := &Scanner{Dial: fake(map[int]bool{22: true, 8080: true}, func(p int) bool { return p > 1000 && p != 8080 }),
		First: 1, Last: 2000, Concurrency: 8}
	r := s.Scan(context.Background(), Job{ID: "node-a", Address: "192.0.2.10"})
	if r.OK {
		t.Fatal("192.0.2.10 is documentation space, not private: must be refused")
	}
	r = s.Scan(context.Background(), Job{ID: "node-a", Address: "10.0.0.5"})
	if !r.OK || !reflect.DeepEqual(r.Open, []int{22}) || r.Closed != 999 || r.Filtered != 1000 {
		t.Fatalf("%+v", r)
	}
	s.Last = 9000
	r = s.Scan(context.Background(), Job{ID: "node-a", Address: "10.0.0.5"})
	if !reflect.DeepEqual(r.Open, []int{22, 8080}) {
		t.Fatalf("%+v", r.Open)
	}
}

func TestAllowed(t *testing.T) {
	for addr, want := range map[string]bool{
		"10.1.2.3": true, "172.16.0.1": true, "192.168.0.9": true,
		"127.0.0.1": false, "8.8.8.8": false, "169.254.1.1": false, "fd00::1": false, "nope": false,
	} {
		if Allowed(addr) != want {
			t.Errorf("Allowed(%s) != %v", addr, want)
		}
	}
}

func TestOfflineNode(t *testing.T) {
	s := &Scanner{Dial: fake(nil, func(int) bool { return true }), Last: 50}
	r := s.Scan(context.Background(), Job{ID: "node-a", Address: "10.0.0.5"})
	if r.OK || r.Error == "" {
		t.Fatalf("%+v", r)
	}
	s.Dial = func(ctx context.Context, a string) (net.Conn, error) {
		return nil, &net.OpError{Op: "dial", Err: syscall.EHOSTUNREACH}
	}
	if r := s.Scan(context.Background(), Job{ID: "node-a", Address: "10.0.0.5"}); r.OK {
		t.Fatalf("%+v", r)
	}
}
