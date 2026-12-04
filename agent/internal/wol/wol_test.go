// SPDX-License-Identifier: AGPL-3.0-or-later

package wol

import (
	"bytes"
	"net"
	"testing"
	"time"
)

func TestParseMAC(t *testing.T) {
	for in, want := range map[string]string{"AA-BB-CC-00-11-22": "aa:bb:cc:00:11:22", " aa:bb:cc:00:11:22 ": "aa:bb:cc:00:11:22"} {
		if got, err := ParseMAC(in); err != nil || got != want {
			t.Fatalf("%q → %q %v", in, got, err)
		}
	}
	for _, bad := range []string{"", "aa:bb:cc:00:11", "aa:bb:cc:00:11:zz", "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00", "aabbcc001122"} {
		if _, err := ParseMAC(bad); err == nil {
			t.Fatalf("%q accepted", bad)
		}
	}
}

func TestBroadcast(t *testing.T) {
	for _, ok := range []string{"255.255.255.255", "192.168.0.255", "10.0.0.255", "172.16.255.255"} {
		if _, err := Broadcast(ok); err != nil {
			t.Fatalf("%s refused: %v", ok, err)
		}
	}
	for _, bad := range []string{"8.8.8.8", "203.0.113.255", "::1", "example.internal", ""} {
		if _, err := Broadcast(bad); err == nil {
			t.Fatalf("%s accepted", bad)
		}
	}
}

func TestPacket(t *testing.T) {
	p, err := Packet("aa:bb:cc:00:11:22")
	if err != nil || len(p) != 102 || !bytes.Equal(p[:6], bytes.Repeat([]byte{0xff}, 6)) {
		t.Fatal(len(p), err)
	}
	mac := []byte{0xaa, 0xbb, 0xcc, 0x00, 0x11, 0x22}
	for i := 0; i < 16; i++ {
		if !bytes.Equal(p[6+i*6:12+i*6], mac) {
			t.Fatalf("repeat %d wrong", i)
		}
	}
}

// Send to a loopback listener (127.0.0.1 is not private, so use the
// packet builder plus a direct write to check the bytes on the wire).
func TestPacketOnTheWire(t *testing.T) {
	ln, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Skip("no loopback UDP")
	}
	defer ln.Close()
	c, err := net.DialUDP("udp4", nil, ln.LocalAddr().(*net.UDPAddr))
	if err != nil {
		t.Fatal(err)
	}
	p, _ := Packet("aa:bb:cc:00:11:22")
	c.Write(p)
	c.Close()
	buf := make([]byte, 200)
	ln.SetReadDeadline(time.Now().Add(2 * time.Second))
	n, _, err := ln.ReadFromUDP(buf)
	if err != nil || n != 102 || !bytes.Equal(buf[:n], p) {
		t.Fatal(n, err)
	}
}
