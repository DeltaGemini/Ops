// SPDX-License-Identifier: AGPL-3.0-or-later

// Package netstate answers one question while the hub is unreachable: does
// this node still look connected to its own network? It reads the routing
// table and interface states from /proc and /sys only.
package netstate

import (
	"bufio"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const (
	Up      = "up"
	Down    = "down"
	Unknown = "unknown"
)

// Check reports Up when the node has an IPv4 default route and at least one
// physical interface whose link is up (bridges and VPN tunnels
// don't count), Down when either is missing, and
// Unknown when the files can't be read.
func Check(procRoot, sysRoot string) string {
	route, ok := hasDefaultRoute(filepath.Join(procRoot, "net", "route"))
	if !ok {
		return Unknown
	}
	link, ok := anyLinkUp(filepath.Join(sysRoot, "class", "net"))
	if !ok {
		return Unknown
	}
	if route && link {
		return Up
	}
	return Down
}

func hasDefaultRoute(path string) (found, ok bool) {
	f, err := os.Open(path)
	if err != nil {
		return false, false
	}
	defer f.Close()
	s := bufio.NewScanner(f)
	s.Scan() // header
	for s.Scan() {
		fields := strings.Fields(s.Text())
		// Iface Destination Gateway Flags ...; a default route has
		// destination 00000000 and the RTF_UP flag set.
		if len(fields) >= 4 && fields[1] == "00000000" && fields[0] != "lo" {
			if flags, err := strconv.ParseUint(fields[3], 16, 32); err == nil && flags&1 == 1 {
				return true, true
			}
		}
	}
	return false, true
}

func anyLinkUp(dir string) (found, ok bool) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return false, false
	}
	for _, e := range entries {
		name := e.Name()
		if virtual(name) {
			continue
		}
		b, err := os.ReadFile(filepath.Join(dir, name, "operstate"))
		if err != nil {
			continue
		}
		if strings.TrimSpace(string(b)) == "up" {
			return true, true
		}
	}
	return false, true
}

// virtual reports interfaces that stay up when the physical network is
// gone: loopback, container bridges and VPN tunnels.
func virtual(name string) bool {
	for _, p := range []string{"lo", "docker", "br-", "veth", "virbr", "tailscale", "wg", "tun", "tap"} {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}
