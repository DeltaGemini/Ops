// SPDX-License-Identifier: AGPL-3.0-or-later

// Package scanner scans container images for known vulnerabilities behind
// a small adapter interface, so the scanner can be swapped (Trivy today,
// Grype possible later) without touching the worker or the hub.
package scanner

import (
	"context"
	"sort"
	"strings"
)

// Job is one image to scan, as the hub hands it out.
type Job struct {
	Digest   string `json:"digest"`   // platform manifest digest, the scan's key
	Ref      string `json:"ref"`      // registry/repository@digest
	Platform string `json:"platform"` // linux/amd64, linux/arm64, ...
	Image    string `json:"image"`    // short name, for logs
}

// Info describes the scanner and its vulnerability database.
type Info struct {
	Name        string `json:"name"`
	Version     string `json:"version"`
	DBUpdatedAt string `json:"db_updated_at"`
}

// Counts are vulnerabilities per severity.
type Counts struct {
	Critical int `json:"critical"`
	High     int `json:"high"`
	Medium   int `json:"medium"`
	Low      int `json:"low"`
	Unknown  int `json:"unknown"`
}

func (c *Counts) add(severity string) {
	switch severity {
	case "critical":
		c.Critical++
	case "high":
		c.High++
	case "medium":
		c.Medium++
	case "low":
		c.Low++
	default:
		c.Unknown++
	}
}

// Vuln is one vulnerability in one package.
type Vuln struct {
	ID        string `json:"id"`
	Severity  string `json:"severity"`
	Package   string `json:"package"`
	Installed string `json:"installed"`
	Fixed     string `json:"fixed"`
	Title     string `json:"title"`
	URL       string `json:"url"`
}

// Result is what the worker sends back for one job.
type Result struct {
	Digest  string `json:"digest"`
	OK      bool   `json:"ok"`
	Error   string `json:"error,omitempty"`
	Scanner Info   `json:"scanner"`
	OS      string `json:"os"`
	Counts  Counts `json:"counts"`
	Fixable Counts `json:"fixable"`
	// Only critical and high vulnerabilities are listed (at most MaxListed);
	// all of them are counted.
	Vulns []Vuln `json:"vulns"`
}

// MaxListed caps how many vulnerabilities a result lists.
const MaxListed = 200

// Scanner is one vulnerability scanner.
type Scanner interface {
	// Info reports the scanner's version and database state.
	Info(ctx context.Context) (Info, error)
	// Scan scans one image straight from its registry.
	Scan(ctx context.Context, job Job) Result
}

// banned lists scanner releases that must never run: compromised builds
// (CVE-2026-33634).
var banned = map[string]map[string]bool{
	"trivy": {"0.69.4": true, "0.69.5": true, "0.69.6": true},
}

// Banned reports whether a scanner release must not be used.
func Banned(name, version string) bool {
	return banned[strings.ToLower(name)][strings.TrimPrefix(version, "v")]
}

var severityRank = map[string]int{"critical": 0, "high": 1, "medium": 2, "low": 3}

// summarise counts every vulnerability once per (id, package) and keeps
// the critical and high ones, fixable first.
func summarise(all []Vuln) (Counts, Counts, []Vuln) {
	var counts, fixable Counts
	seen := map[string]bool{}
	listed := []Vuln{} // never null in JSON
	for _, v := range all {
		k := v.ID + "\x00" + v.Package
		if seen[k] {
			continue
		}
		seen[k] = true
		counts.add(v.Severity)
		if v.Fixed != "" {
			fixable.add(v.Severity)
		}
		if v.Severity == "critical" || v.Severity == "high" {
			listed = append(listed, v)
		}
	}
	sort.SliceStable(listed, func(i, j int) bool {
		a, b := listed[i], listed[j]
		if severityRank[a.Severity] != severityRank[b.Severity] {
			return severityRank[a.Severity] < severityRank[b.Severity]
		}
		if (a.Fixed != "") != (b.Fixed != "") {
			return a.Fixed != ""
		}
		return a.ID < b.ID
	})
	if len(listed) > MaxListed {
		listed = listed[:MaxListed]
	}
	return counts, fixable, listed
}

func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	// Don't cut a UTF-8 sequence in half.
	for n > 0 && n < len(s) && s[n]&0xC0 == 0x80 {
		n--
	}
	return s[:n]
}
