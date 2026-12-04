// SPDX-License-Identifier: AGPL-3.0-or-later

// Package listen reports what a node listens on, and its LAN address, for
// the hub's exposure checks. It reads /proc and /sys only: no process
// names (those would need root), no connections, no traffic.
//
// The agent runs in the host's network namespace (network_mode: host, or
// as a systemd service), so /proc/net shows the host's sockets.
package listen

import (
	"bufio"
	"encoding/hex"
	"net"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// Socket is one listening socket.
type Socket struct {
	Proto string `json:"proto"` // tcp or udp
	Addr  string `json:"addr"`  // 0.0.0.0, ::, or a specific address
	Port  int    `json:"port"`
}

// Network is what the agent reports.
type Network struct {
	// LAN holds the private IPv4 addresses of the interface carrying the
	// default route: what the worker's port scan connects to.
	LAN       []string `json:"lan"`
	Listening []Socket `json:"listening"`
	// Docker is true when a Docker bridge exists, even if the agent has no
	// access to Docker on this node.
	Docker bool `json:"docker"`
}

const maxSockets = 512

// Read collects the network facts. addrs returns an interface's addresses
// (net.InterfaceByName in production); procRoot and sysRoot are normally
// /proc and /sys.
func Read(procRoot, sysRoot string, addrs func(string) ([]net.IP, error)) Network {
	n := Network{LAN: []string{}, Listening: []Socket{}}
	lo, hi := ephemeral(filepath.Join(procRoot, "sys", "net", "ipv4", "ip_local_port_range"))
	seen := map[Socket]bool{}
	for _, f := range []struct{ file, proto string }{
		{"tcp", "tcp"}, {"tcp6", "tcp"}, {"udp", "udp"}, {"udp6", "udp"},
	} {
		for _, s := range sockets(filepath.Join(procRoot, "net", f.file), f.proto) {
			// UDP sockets in the ephemeral range are clients waiting for
			// answers (DNS lookups, discovery), not services.
			if s.Proto == "udp" && s.Port >= lo && s.Port <= hi {
				continue
			}
			if !seen[s] {
				seen[s] = true
				n.Listening = append(n.Listening, s)
			}
		}
	}
	sort.Slice(n.Listening, func(i, j int) bool {
		a, b := n.Listening[i], n.Listening[j]
		if a.Proto != b.Proto {
			return a.Proto < b.Proto // tcp first
		}
		if a.Port != b.Port {
			return a.Port < b.Port
		}
		return a.Addr < b.Addr
	})
	if len(n.Listening) > maxSockets {
		n.Listening = n.Listening[:maxSockets]
	}
	if iface := defaultIface(filepath.Join(procRoot, "net", "route")); iface != "" && addrs != nil {
		if ips, err := addrs(iface); err == nil {
			for _, ip := range ips {
				if v4 := ip.To4(); v4 != nil && v4.IsPrivate() {
					n.LAN = append(n.LAN, v4.String())
				}
			}
		}
	}
	if _, err := os.Stat(filepath.Join(sysRoot, "class", "net", "docker0")); err == nil {
		n.Docker = true
	}
	return n
}

// InterfaceAddrs returns an interface's IP addresses.
func InterfaceAddrs(name string) ([]net.IP, error) {
	ifc, err := net.InterfaceByName(name)
	if err != nil {
		return nil, err
	}
	list, err := ifc.Addrs()
	if err != nil {
		return nil, err
	}
	var out []net.IP
	for _, a := range list {
		if ipn, ok := a.(*net.IPNet); ok {
			out = append(out, ipn.IP)
		}
	}
	return out, nil
}

func ephemeral(path string) (int, int) {
	b, err := os.ReadFile(path)
	if err == nil {
		if f := strings.Fields(string(b)); len(f) == 2 {
			lo, e1 := strconv.Atoi(f[0])
			hi, e2 := strconv.Atoi(f[1])
			if e1 == nil && e2 == nil && lo > 0 && hi >= lo {
				return lo, hi
			}
		}
	}
	return 32768, 60999 // the kernel's default
}

// sockets reads one /proc/net table. TCP sockets count when listening;
// UDP sockets when bound and not connected to a peer.
func sockets(path, proto string) []Socket {
	f, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer f.Close()
	var out []Socket
	s := bufio.NewScanner(f)
	s.Scan() // header
	for s.Scan() {
		fields := strings.Fields(s.Text())
		if len(fields) < 4 {
			continue
		}
		state := fields[3]
		if proto == "tcp" && state != "0A" { // LISTEN
			continue
		}
		if proto == "udp" && (state != "07" || !strings.HasSuffix(fields[2], ":0000")) {
			continue
		}
		ip, port, ok := parseAddr(fields[1])
		if !ok || port == 0 || ip.IsLoopback() {
			continue
		}
		out = append(out, Socket{Proto: proto, Addr: ip.String(), Port: port})
	}
	return out
}

// parseAddr decodes "0100007F:1F90": the address as 32-bit words in host
// (little-endian) order, then the port.
func parseAddr(v string) (net.IP, int, bool) {
	host, portHex, ok := strings.Cut(v, ":")
	if !ok {
		return nil, 0, false
	}
	port, err := strconv.ParseUint(portHex, 16, 16)
	if err != nil {
		return nil, 0, false
	}
	raw, err := hex.DecodeString(host)
	if err != nil || (len(raw) != 4 && len(raw) != 16) {
		return nil, 0, false
	}
	ip := make(net.IP, len(raw))
	for w := 0; w < len(raw); w += 4 {
		ip[w], ip[w+1], ip[w+2], ip[w+3] = raw[w+3], raw[w+2], raw[w+1], raw[w]
	}
	if v4 := ip.To4(); v4 != nil {
		ip = v4
	}
	return ip, int(port), true
}

// defaultIface is the physical interface with the best IPv4 default route.
func defaultIface(path string) string {
	f, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer f.Close()
	best, bestMetric := "", -1
	s := bufio.NewScanner(f)
	s.Scan()
	for s.Scan() {
		// Iface Destination Gateway Flags RefCnt Use Metric Mask ...
		fl := strings.Fields(s.Text())
		if len(fl) < 8 || fl[1] != "00000000" || fl[7] != "00000000" || virtual(fl[0]) {
			continue
		}
		flags, err := strconv.ParseUint(fl[3], 16, 32)
		if err != nil || flags&1 == 0 {
			continue
		}
		metric, _ := strconv.Atoi(fl[6])
		if bestMetric < 0 || metric < bestMetric {
			best, bestMetric = fl[0], metric
		}
	}
	return best
}

func virtual(name string) bool {
	for _, p := range []string{"lo", "docker", "br-", "veth", "virbr", "tailscale", "wg", "tun", "tap"} {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}
