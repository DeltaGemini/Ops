// SPDX-License-Identifier: AGPL-3.0-or-later

// Package host reads basic facts about the host from read-only files.
package host

import (
	"bufio"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

type Info struct {
	Hostname string  `json:"hostname"`
	OS       string  `json:"os"`
	Kernel   string  `json:"kernel"`
	Arch     string  `json:"arch"`
	Uptime   float64 `json:"uptime"`
}

func readTrim(path string) string {
	b, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

func osRelease(path string) string {
	f, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer f.Close()
	s := bufio.NewScanner(f)
	for s.Scan() {
		if v, ok := strings.CutPrefix(s.Text(), "PRETTY_NAME="); ok {
			return strings.Trim(v, `"'`)
		}
	}
	return ""
}

// Read collects host facts. root is where the host's /etc is visible ("/"
// when running directly on the host, or a read-only mount in a container).
// procRoot is normally "/proc".
func Read(root, procRoot string) Info {
	info := Info{Arch: runtime.GOARCH}
	info.Hostname = readTrim(filepath.Join(root, "etc", "hostname"))
	if info.Hostname == "" {
		info.Hostname, _ = os.Hostname()
	}
	info.OS = osRelease(filepath.Join(root, "etc", "os-release"))
	if info.OS == "" {
		info.OS = osRelease(filepath.Join(root, "usr", "lib", "os-release"))
	}
	info.Kernel = readTrim(filepath.Join(procRoot, "sys", "kernel", "osrelease"))
	if fields := strings.Fields(readTrim(filepath.Join(procRoot, "uptime"))); len(fields) > 0 {
		info.Uptime, _ = strconv.ParseFloat(fields[0], 64)
	}
	return info
}
