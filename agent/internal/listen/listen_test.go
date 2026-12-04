// SPDX-License-Identifier: AGPL-3.0-or-later

package listen

import (
	"net"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func write(t *testing.T, path, data string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0o644); err != nil {
		t.Fatal(err)
	}
}

const header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

func TestRead(t *testing.T) {
	proc, sys := t.TempDir(), t.TempDir()
	write(t, filepath.Join(proc, "net", "tcp"), header+
		"   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1\n"+
		"   1: 0100007F:0CEF 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2\n"+ // 127.0.0.1:3311, loopback
		"   2: 0201000A:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 3\n"+ // 10.0.1.2:8080
		"   3: 0201000A:1F90 0301000A:D431 01 00000000:00000000 00:00000000 00000000     0        0 4\n") // established
	write(t, filepath.Join(proc, "net", "tcp6"), header+
		"   0: 00000000000000000000000000000000:0016 00000000000000000000000000000000:0000 0A 0 0 0 0 0 5\n"+
		"   1: 00000000000000000000000001000000:0019 00000000000000000000000000000000:0000 0A 0 0 0 0 0 6\n") // ::1:25
	write(t, filepath.Join(proc, "net", "udp"), header+
		"   0: 00000000:0035 00000000:0000 07 0 0 0 0 0 7\n"+ // :53
		"   1: 00000000:B3E3 00000000:0000 07 0 0 0 0 0 8\n") // 46051, ephemeral
	write(t, filepath.Join(proc, "net", "route"),
		"Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"+
			"docker0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n"+
			"eth0\t00000000\t0101000A\t0003\t0\t0\t100\t00000000\n"+
			"eth0\t0001000A\t00000000\t0001\t0\t0\t100\t00FFFFFF\n")
	write(t, filepath.Join(sys, "class", "net", "docker0", "operstate"), "up\n")

	var asked string
	n := Read(proc, sys, func(name string) ([]net.IP, error) {
		asked = name
		return []net.IP{net.ParseIP("10.0.1.2"), net.ParseIP("203.0.113.9"), net.ParseIP("fe80::1")}, nil
	})
	if asked != "eth0" {
		t.Fatalf("asked for %q", asked)
	}
	want := []Socket{
		{"tcp", "0.0.0.0", 22}, {"tcp", "::", 22}, {"tcp", "10.0.1.2", 8080}, {"udp", "0.0.0.0", 53},
	}
	if !reflect.DeepEqual(n.Listening, want) {
		t.Fatalf("listening = %+v", n.Listening)
	}
	if !reflect.DeepEqual(n.LAN, []string{"10.0.1.2"}) || !n.Docker {
		t.Fatalf("lan = %v docker = %v", n.LAN, n.Docker)
	}
}

func TestMissingFilesGiveEmptyLists(t *testing.T) {
	n := Read(t.TempDir(), t.TempDir(), nil)
	if n.LAN == nil || n.Listening == nil || len(n.Listening) != 0 || n.Docker {
		t.Fatalf("%+v", n)
	}
}
