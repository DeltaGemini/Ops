// SPDX-License-Identifier: AGPL-3.0-or-later

// Package wol sends Wake-on-LAN magic packets: 6 bytes of 0xFF followed by
// the target's MAC address 16 times, as one UDP datagram to a broadcast
// address on port 9. Nothing is received.
package wol

import (
	"errors"
	"fmt"
	"net"
	"regexp"
	"strings"
)

var reMAC = regexp.MustCompile(`^[0-9a-f]{2}(:[0-9a-f]{2}){5}$`)

// ParseMAC accepts aa:bb:cc:dd:ee:ff or aa-bb-cc-dd-ee-ff, any case, and
// returns the lower-case colon form.
func ParseMAC(s string) (string, error) {
	m := strings.ToLower(strings.ReplaceAll(strings.TrimSpace(s), "-", ":"))
	if !reMAC.MatchString(m) || m == "00:00:00:00:00:00" || m == "ff:ff:ff:ff:ff:ff" {
		return "", errors.New("not a MAC address (aa:bb:cc:dd:ee:ff)")
	}
	return m, nil
}

// Broadcast checks a destination: 255.255.255.255, or an IPv4 address in a
// private range (normally the LAN's broadcast address, such as
// 192.168.0.255). Public addresses are refused, so a packet can't be aimed
// at the internet.
func Broadcast(s string) (net.IP, error) {
	ip := net.ParseIP(strings.TrimSpace(s)).To4()
	if ip == nil {
		return nil, errors.New("broadcast must be an IPv4 address")
	}
	if ip.Equal(net.IPv4bcast) || ip.IsPrivate() {
		return ip, nil
	}
	return nil, errors.New("broadcast must be 255.255.255.255 or a private address")
}

// Packet builds the magic packet for a MAC in colon form.
func Packet(mac string) ([]byte, error) {
	hw, err := net.ParseMAC(mac)
	if err != nil || len(hw) != 6 {
		return nil, errors.New("not a MAC address")
	}
	p := make([]byte, 0, 102)
	for i := 0; i < 6; i++ {
		p = append(p, 0xff)
	}
	for i := 0; i < 16; i++ {
		p = append(p, hw...)
	}
	return p, nil
}

// Send sends the magic packet for mac to broadcast:9. Go enables
// SO_BROADCAST on UDP sockets, so no special privilege is needed.
func Send(mac, broadcast string) error {
	m, err := ParseMAC(mac)
	if err != nil {
		return err
	}
	ip, err := Broadcast(broadcast)
	if err != nil {
		return err
	}
	pkt, _ := Packet(m)
	conn, err := net.DialUDP("udp4", nil, &net.UDPAddr{IP: ip, Port: 9})
	if err != nil {
		return fmt.Errorf("can't open a UDP socket: %w", err)
	}
	defer conn.Close()
	if _, err := conn.Write(pkt); err != nil {
		return fmt.Errorf("can't send the packet: %w", err)
	}
	return nil
}
