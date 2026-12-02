// SPDX-License-Identifier: AGPL-3.0-or-later

package netstate

import (
	"os"
	"path/filepath"
	"testing"
)

func fixture(t *testing.T, route string, links map[string]string) (string, string) {
	t.Helper()
	dir := t.TempDir()
	proc, sys := filepath.Join(dir, "proc"), filepath.Join(dir, "sys")
	os.MkdirAll(filepath.Join(proc, "net"), 0o755)
	os.WriteFile(filepath.Join(proc, "net", "route"), []byte(
		"Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"+route), 0o644)
	for name, state := range links {
		os.MkdirAll(filepath.Join(sys, "class", "net", name), 0o755)
		os.WriteFile(filepath.Join(sys, "class", "net", name, "operstate"), []byte(state+"\n"), 0o644)
	}
	return proc, sys
}

const defaultRoute = "eth0\t00000000\t0100000A\t0003\t0\t0\t0\t00000000\n"

func TestCheck(t *testing.T) {
	cases := []struct {
		name  string
		route string
		links map[string]string
		want  string
	}{
		{"connected", defaultRoute, map[string]string{"lo": "unknown", "eth0": "up"}, Up},
		{"link down", defaultRoute, map[string]string{"eth0": "down", "docker0": "up", "tailscale0": "unknown"}, Down},
		{"no default route", "eth0\t0000000A\t00000000\t0001\t0\t0\t0\t00FFFFFF\n", map[string]string{"eth0": "up"}, Down},
		{"route not up", "eth0\t00000000\t0100000A\t000A\t0\t0\t0\t00000000\n", map[string]string{"eth0": "up"}, Down},
	}
	for _, c := range cases {
		proc, sys := fixture(t, c.route, c.links)
		if got := Check(proc, sys); got != c.want {
			t.Errorf("%s: got %s, want %s", c.name, got, c.want)
		}
	}
	if got := Check("/nonexistent", "/nonexistent"); got != Unknown {
		t.Errorf("unreadable: got %s", got)
	}
}
