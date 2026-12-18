// SPDX-License-Identifier: AGPL-3.0-or-later

// Package scanner scans container images for known vulnerabilities behind
// a small adapter interface, so the scanner can be swapped (Trivy today,
// Grype possible later) without touching the worker or the hub.
package scanner

import (
	"context"
	"slices"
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

// Vuln is one vulnerability. A vulnerability found in several packages
// (Debian splits krb5 into four, for example) is one Vuln with the
// packages, installed versions and fixed versions comma-separated.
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
	// Counts are unique vulnerabilities (one per ID), leaving out those
	// only in kernel packages, which Kernel counts instead.
	Counts  Counts `json:"counts"`
	Fixable Counts `json:"fixable"`
	// Kernel counts vulnerabilities found only in kernel headers and
	// kernel packages: a container runs on the host's kernel, so these
	// aren't what it runs.
	Kernel Counts `json:"kernel"`
	// Checked says what Trivy found to check: "os-pkgs (debian)",
	// "lang-pkgs (python-pkg)" and so on. Empty means it found nothing it
	// could check, so no findings proves nothing.
	Checked []string `json:"checked"`
	// Only critical and high vulnerabilities are listed (at most MaxListed);
	// all of them are counted.
	Vulns []Vuln `json:"vulns"`
	// Packages sums up the critical and high vulnerabilities per package
	// (or group of packages found together, such as chromium and
	// chromium-common), over all of them rather than only those listed.
	// Most affected first, at most MaxPackages.
	Packages []Package `json:"packages"`
}

// Package is one package's (or package group's) share of the critical
// and high vulnerabilities.
type Package struct {
	Name      string `json:"name"`
	Installed string `json:"installed"`
	// Fixed lists the distinct fixed versions, comma-separated.
	Fixed    string `json:"fixed"`
	Critical int    `json:"critical"`
	High     int    `json:"high"`
	// Fixable counts those with a fixed version.
	Fixable int `json:"fixable"`
}

// MaxListed caps how many vulnerabilities a result lists.
const MaxListed = 200

// MaxPackages caps how many packages a result sums up.
const MaxPackages = 60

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

// IsKernelPackage reports whether a package is kernel headers or a
// kernel itself, which a container never runs (it uses the host's).
func IsKernelPackage(name string) bool {
	n := strings.ToLower(name)
	switch n {
	case "linux-libc-dev", "linux-headers", "linux-api-headers", "linux-source", "kernel", "kernel-headers",
		"kernel-devel", "kernel-core", "kernel-modules":
		return true
	}
	for _, p := range []string{"linux-headers-", "linux-image-", "linux-modules-", "linux-kbuild-", "linux-source-",
		"linux-tools-", "linux-cloud-tools-", "kernel-headers-", "kernel-devel-"} {
		if strings.HasPrefix(n, p) {
			return true
		}
	}
	return false
}

// merged collects one vulnerability across the packages it was found in.
type merged struct {
	v                      Vuln
	pkgs, installed, fixed []string
	kernelOnly             bool
}

func addUnique(list []string, s string) []string {
	if s == "" || slices.Contains(list, s) {
		return list
	}
	return append(list, s)
}

// summarise counts every vulnerability once per ID (at its worst
// severity), counts the ones found only in kernel packages apart, and
// keeps the critical and high ones, fixable first.
func summarise(all []Vuln) (Counts, Counts, Counts, []Vuln, []Package) {
	var counts, fixable, kernel Counts
	byID := map[string]*merged{}
	var order []string
	for _, v := range all {
		m, ok := byID[v.ID]
		if !ok {
			m = &merged{v: v, kernelOnly: true}
			byID[v.ID] = m
			order = append(order, v.ID)
		} else if severityRank[v.Severity] < severityRank[m.v.Severity] || m.v.Severity == "" {
			title, url := m.v.Title, m.v.URL
			m.v = v
			if m.v.Title == "" {
				m.v.Title = title
			}
			if m.v.URL == "" {
				m.v.URL = url
			}
		}
		if m.v.Title == "" {
			m.v.Title = v.Title
		}
		if m.v.URL == "" {
			m.v.URL = v.URL
		}
		if IsKernelPackage(v.Package) {
			continue
		}
		m.kernelOnly = false
		m.pkgs = addUnique(m.pkgs, v.Package)
		m.installed = addUnique(m.installed, v.Installed)
		m.fixed = addUnique(m.fixed, v.Fixed)
	}
	listed := []Vuln{} // never null in JSON
	for _, id := range order {
		m := byID[id]
		if m.kernelOnly {
			kernel.add(m.v.Severity)
			continue
		}
		v := m.v
		v.Package = clip(strings.Join(m.pkgs, ", "), 200)
		v.Installed = clip(strings.Join(m.installed, ", "), 120)
		v.Fixed = clip(strings.Join(m.fixed, ", "), 200)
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
	packages := packageSummary(listed)
	if len(listed) > MaxListed {
		listed = listed[:MaxListed]
	}
	return counts, fixable, kernel, listed, packages
}

// packageSummary sums up critical and high vulnerabilities per package
// group, most critical first, then most high, then by name.
func packageSummary(vulns []Vuln) []Package {
	byName := map[string]*Package{}
	var order []string
	for _, v := range vulns {
		if v.Package == "" {
			continue
		}
		p, ok := byName[v.Package]
		if !ok {
			p = &Package{Name: v.Package, Installed: v.Installed}
			byName[v.Package] = p
			order = append(order, v.Package)
		}
		if v.Severity == "critical" {
			p.Critical++
		} else {
			p.High++
		}
		if v.Fixed != "" {
			p.Fixable++
			for _, f := range strings.Split(v.Fixed, ", ") {
				if f != "" && !slices.Contains(strings.Split(p.Fixed, ", "), f) {
					if p.Fixed == "" {
						p.Fixed = f
					} else {
						p.Fixed += ", " + f
					}
				}
			}
		}
	}
	out := make([]Package, 0, len(order))
	for _, name := range order {
		p := *byName[name]
		p.Fixed = clip(p.Fixed, 200)
		out = append(out, p)
	}
	sort.SliceStable(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if a.Critical != b.Critical {
			return a.Critical > b.Critical
		}
		if a.High != b.High {
			return a.High > b.High
		}
		return a.Name < b.Name
	})
	if len(out) > MaxPackages {
		out = out[:MaxPackages]
	}
	return out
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
