// SPDX-License-Identifier: AGPL-3.0-or-later

// Package hostreport reads a node's host-level security facts: failed SSH
// logins, pending package updates, whether a reboot is needed, and the
// firewall's state, and (as root) each drive's SMART health. It only reads,
// with fixed commands and arguments.
//
// The executor runs it as root (signed host_report command) on nodes where
// the agent is a container. An agent running directly on the host runs it
// natively, with whatever its user may read.
package hostreport

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Report is what goes to the hub.
type Report struct {
	CollectedAt    float64   `json:"collected_at"`
	Source         string    `json:"source"` // executor or agent
	SSH            *SSH      `json:"ssh,omitempty"`
	Updates        *Updates  `json:"updates,omitempty"`
	Firewall       *Firewall `json:"firewall,omitempty"`
	RebootRequired bool      `json:"reboot_required"`
	// Disks is each drive's SMART health (executor only: it needs root).
	Disks []Disk `json:"disks,omitempty"`
	// Problems lists what couldn't be read, in words.
	Problems []string `json:"problems"`
}

type SSH struct {
	Failed24h    int      `json:"failed_24h"`
	Failed7d     int      `json:"failed_7d"`
	InvalidUsers int      `json:"invalid_users_7d"`
	Sources      []Source `json:"sources"` // the busiest addresses over 7 days
}

type Source struct {
	Address string `json:"address"`
	Count   int    `json:"count"`
}

type Updates struct {
	Manager  string   `json:"manager"` // apt or pacman
	Pending  int      `json:"pending"`
	Security int      `json:"security"` // apt only; pacman doesn't label security updates
	Packages []string `json:"packages"` // security ones first, at most 30 names
	// ListsAt is when the package lists were last refreshed (apt), and
	// UpgradedAt when the last full upgrade ran (pacman); 0 if unknown.
	ListsAt    float64 `json:"lists_at"`
	UpgradedAt float64 `json:"upgraded_at"`
	// Unread lists the configured apt sources ("site suite") that have no
	// package list, so apt can't see their updates (apt only).
	Unread []string `json:"unread,omitempty"`
}

type Firewall struct {
	Tool        string `json:"tool"`   // iptables, ufw or firewalld
	Active      bool   `json:"active"` // something filters incoming traffic
	InputPolicy string `json:"input_policy,omitempty"`
	InputRules  int    `json:"input_rules"`
	// DockerUser is the number of rules in the DOCKER-USER chain, or -1
	// when there's no such chain (or it couldn't be read).
	DockerUser    int    `json:"docker_user"`
	V6InputPolicy string `json:"v6_input_policy,omitempty"`
}

// Runner runs a program with a fixed environment; tests replace it.
type Runner interface {
	Run(ctx context.Context, name string, args ...string) (stdout []byte, err error)
}

type ExecRunner struct{ Env []string }

func (r ExecRunner) Run(ctx context.Context, name string, args ...string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = r.Env
	if cmd.Env == nil {
		cmd.Env = []string{"PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C", "LC_ALL=C"}
	}
	var out bytes.Buffer
	cmd.Stdout = &limited{w: &out, n: 8 << 20}
	err := cmd.Run()
	return out.Bytes(), err
}

type limited struct {
	w *bytes.Buffer
	n int
}

func (l *limited) Write(p []byte) (int, error) {
	if l.n <= 0 {
		return len(p), nil
	}
	if len(p) > l.n {
		l.w.Write(p[:l.n])
		l.n = 0
		return len(p), nil
	}
	l.n -= len(p)
	return l.w.Write(p)
}

// Reader collects a report.
type Reader struct {
	Run    Runner
	Root   string // "/" normally
	Source string
	// AsRoot: firewall rules can be read with iptables. Without root the
	// agent reads ufw's settings files instead.
	AsRoot bool
	Now    func() time.Time
}

func (r *Reader) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

func (r *Reader) path(p string) string { return filepath.Join(r.Root, p) }

// Read collects everything, each part on its own: one failing doesn't stop
// the others.
func (r *Reader) Read(ctx context.Context) Report {
	rep := Report{CollectedAt: float64(r.now().Unix()), Source: r.Source, Problems: []string{}}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Minute)
	defer cancel()
	if ssh, err := r.ssh(ctx); err != nil {
		rep.Problems = append(rep.Problems, "failed logins: "+err.Error())
	} else {
		rep.SSH = ssh
	}
	if up, err := r.updates(ctx); err != nil {
		rep.Problems = append(rep.Problems, "updates: "+err.Error())
	} else {
		rep.Updates = up
	}
	if fw, err := r.firewall(ctx); err != nil {
		rep.Problems = append(rep.Problems, "firewall: "+err.Error())
	} else {
		rep.Firewall = fw
	}
	if _, err := os.Stat(r.path("/run/reboot-required")); err == nil {
		rep.RebootRequired = true
	}
	if r.AsRoot {
		if disks, err := r.disks(ctx); err != nil {
			rep.Problems = append(rep.Problems, "disk health: "+err.Error())
		} else {
			rep.Disks = disks
		}
	}
	return rep
}

// --- SSH ----------------------------------------------------------------------

var (
	reFailed  = regexp.MustCompile(`Failed (?:password|publickey|keyboard-interactive/pam|none) for (?:invalid user )?\S* ?from (\S+)`)
	reInvalid = regexp.MustCompile(`Invalid user \S* ?from (\S+)`)
	rePAM     = regexp.MustCompile(`authentication failure;.*rhost=(\S+)`)
)

func (r *Reader) ssh(ctx context.Context) (*SSH, error) {
	out, err := r.Run.Run(ctx, "journalctl", "--no-pager", "--quiet", "--output=short-unix",
		"--since=-7d", "--unit=ssh.service", "--unit=sshd.service")
	if err != nil {
		if missing(err) {
			return nil, errors.New("journalctl isn't available")
		}
		return nil, errors.New("couldn't read the journal (the agent's user needs the systemd-journal group)")
	}
	now := r.now()
	s := &SSH{Sources: []Source{}}
	counts := map[string]int{}
	sc := bufio.NewScanner(bytes.NewReader(out))
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	for sc.Scan() {
		line := sc.Text()
		ts, msg, ok := strings.Cut(line, " ")
		if !ok {
			continue
		}
		when, err := strconv.ParseFloat(ts, 64)
		if err != nil {
			continue
		}
		var addr string
		switch {
		case reFailed.MatchString(msg):
			addr = reFailed.FindStringSubmatch(msg)[1]
			s.Failed7d++
			if now.Sub(time.Unix(int64(when), 0)) <= 24*time.Hour {
				s.Failed24h++
			}
		case reInvalid.MatchString(msg):
			addr = reInvalid.FindStringSubmatch(msg)[1]
			s.InvalidUsers++
		case rePAM.MatchString(msg):
			addr = rePAM.FindStringSubmatch(msg)[1]
		default:
			continue
		}
		counts[addr]++
	}
	for a, n := range counts {
		s.Sources = append(s.Sources, Source{Address: clip(a, 64), Count: n})
	}
	sort.Slice(s.Sources, func(i, j int) bool {
		if s.Sources[i].Count != s.Sources[j].Count {
			return s.Sources[i].Count > s.Sources[j].Count
		}
		return s.Sources[i].Address < s.Sources[j].Address
	})
	if len(s.Sources) > 5 {
		s.Sources = s.Sources[:5]
	}
	return s, nil
}

// --- updates ------------------------------------------------------------------

var reInst = regexp.MustCompile(`^Inst (\S+) (?:\[[^\]]*\] )?\(([^)]*)\)`)

func (r *Reader) updates(ctx context.Context) (*Updates, error) {
	if _, err := os.Stat(r.path("/var/lib/dpkg/status")); err == nil {
		return r.apt(ctx)
	}
	if _, err := os.Stat(r.path("/var/lib/pacman/local")); err == nil {
		return r.pacman(ctx)
	}
	return nil, errors.New("no supported package manager (apt or pacman)")
}

func (r *Reader) apt(ctx context.Context) (*Updates, error) {
	out, err := r.Run.Run(ctx, "apt-get", "--simulate", "-o", "Debug::NoLocking=1", "-o", "APT::Get::Show-User-Simulation-Note=false",
		"dist-upgrade")
	if err != nil {
		return nil, errors.New("apt-get --simulate failed")
	}
	u := &Updates{Manager: "apt", Packages: []string{}}
	var sec, other []string
	for _, line := range strings.Split(string(out), "\n") {
		m := reInst.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		u.Pending++
		if strings.Contains(m[2], "-security") || strings.Contains(m[2], "Debian-Security") {
			u.Security++
			sec = append(sec, m[1])
		} else {
			other = append(other, m[1])
		}
	}
	u.Packages = names(append(sec, other...))
	u.ListsAt = r.listsAt()
	u.Unread = r.unreadSources(ctx)
	return u, nil
}

// listsAt is when apt last refreshed its lists. apt.systemd.daily touches
// update-stamp after each successful refresh (update-success-stamp on some
// systems). A Release file's time is only a lower bound: apt gives each
// file the server's Last-Modified time and leaves unchanged files alone.
func (r *Reader) listsAt() float64 {
	var at float64
	newer := func(p string) {
		if st, err := os.Stat(p); err == nil && float64(st.ModTime().Unix()) > at {
			at = float64(st.ModTime().Unix())
		}
	}
	newer(r.path("/var/lib/apt/periodic/update-stamp"))
	newer(r.path("/var/lib/apt/periodic/update-success-stamp"))
	matches, _ := filepath.Glob(r.path("/var/lib/apt/lists/*Release"))
	for _, m := range matches {
		newer(m)
	}
	return at
}

// unreadSources lists the configured sources that have no package list.
// apt-get update only warns when a source fails (a missing signing key, a
// suite that no longer exists), so such a source can go unseen for months.
// apt-get indextargets lists every file apt would download, and where it
// keeps it; reading it changes nothing.
func (r *Reader) unreadSources(ctx context.Context) []string {
	out, err := r.Run.Run(ctx, "apt-get", "indextargets", "--no-release-info", "Created-By: Packages")
	if err != nil {
		return nil
	}
	found := map[string]bool{} // site suite → has at least one list
	for _, rec := range strings.Split(string(out), "\n\n") {
		f := map[string]string{}
		for _, line := range strings.Split(rec, "\n") {
			if k, v, ok := strings.Cut(line, ": "); ok {
				f[k] = strings.TrimSpace(v)
			}
		}
		name := f["Filename"]
		if name == "" || f["Optional"] == "yes" || !strings.HasPrefix(name, "/var/lib/apt/lists/") ||
			strings.Contains(name, "..") {
			continue
		}
		site := strings.TrimSpace(f["Site"] + " " + f["Release"])
		if found[site] {
			continue
		}
		m, _ := filepath.Glob(r.path(name) + "*")
		found[site] = len(m) > 0
	}
	var missing []string
	for site, ok := range found {
		if !ok {
			missing = append(missing, site)
		}
	}
	sort.Strings(missing)
	if len(missing) > 20 {
		missing = missing[:20]
	}
	return missing
}

var reUpgrade = regexp.MustCompile(`^\[([0-9T:+-]+)\] \[PACMAN\] starting full system upgrade`)

func (r *Reader) pacman(ctx context.Context) (*Updates, error) {
	u := &Updates{Manager: "pacman", Packages: []string{}}
	if b, err := os.ReadFile(r.path("/var/log/pacman.log")); err == nil {
		for _, line := range strings.Split(string(b), "\n") {
			if m := reUpgrade.FindStringSubmatch(line); m != nil {
				if t, err := time.Parse("2006-01-02T15:04:05-0700", m[1]); err == nil {
					u.UpgradedAt = float64(t.Unix())
				}
			}
		}
	}
	// checkupdates syncs a private copy of the package database and leaves
	// the system's alone. It exits 2 when there's nothing to update.
	out, err := r.Run.Run(ctx, "checkupdates")
	var exit *exec.ExitError
	if err != nil && (!errors.As(err, &exit) || exit.ExitCode() != 2) {
		if missing(err) {
			return nil, errors.New("checkupdates isn't installed (it comes with pacman-contrib)")
		}
		return nil, errors.New("checkupdates failed (no network to the mirrors?)")
	}
	var pkgs []string
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		if f := strings.Fields(line); len(f) >= 4 && f[2] == "->" {
			pkgs = append(pkgs, f[0])
		}
	}
	u.Pending = len(pkgs)
	u.Packages = names(pkgs)
	return u, nil
}

func names(pkgs []string) []string {
	if len(pkgs) > 30 {
		pkgs = pkgs[:30]
	}
	out := make([]string, 0, len(pkgs))
	for _, p := range pkgs {
		out = append(out, clip(p, 80))
	}
	return out
}

// --- firewall -----------------------------------------------------------------

func (r *Reader) firewall(ctx context.Context) (*Firewall, error) {
	if r.AsRoot {
		return r.iptables(ctx)
	}
	return r.ufwFiles(ctx)
}

func (r *Reader) iptables(ctx context.Context) (*Firewall, error) {
	out, err := r.Run.Run(ctx, "iptables", "-S", "INPUT")
	if err != nil {
		if missing(err) {
			return nil, errors.New("iptables isn't installed")
		}
		return nil, errors.New("iptables -S failed (the executor's unit must allow AF_NETLINK)")
	}
	fw := &Firewall{Tool: "iptables", DockerUser: -1}
	fw.InputPolicy, fw.InputRules, fw.Active = chain(string(out), "INPUT")
	if out, err := r.Run.Run(ctx, "iptables", "-S", "DOCKER-USER"); err == nil {
		_, fw.DockerUser, _ = chain(string(out), "DOCKER-USER")
	}
	if out, err := r.Run.Run(ctx, "ip6tables", "-S", "INPUT"); err == nil {
		fw.V6InputPolicy, _, _ = chain(string(out), "INPUT")
	}
	if active, _ := r.isActive(ctx, "ufw"); active {
		fw.Tool = "ufw"
	} else if active, _ := r.isActive(ctx, "firewalld"); active {
		fw.Tool = "firewalld"
		fw.Active = true
	}
	return fw, nil
}

// chain reads `iptables -S CHAIN`: its policy, how many rules it has, and
// whether it blocks anything (a DROP or REJECT policy, a DROP or REJECT
// rule, or a jump to another chain, which is how ufw and others work).
func chain(out, name string) (policy string, rules int, blocks bool) {
	for _, line := range strings.Split(out, "\n") {
		f := strings.Fields(line)
		switch {
		case len(f) >= 3 && f[0] == "-P" && f[1] == name:
			policy = f[2]
			if policy == "DROP" || policy == "REJECT" {
				blocks = true
			}
		case len(f) >= 2 && f[0] == "-A" && f[1] == name:
			rules++
			for i := 2; i+1 < len(f); i++ {
				if f[i] == "-j" && f[i+1] != "ACCEPT" && f[i+1] != "RETURN" && f[i+1] != "LOG" {
					blocks = true
				}
			}
		}
	}
	return policy, rules, blocks
}

func (r *Reader) isActive(ctx context.Context, unit string) (bool, error) {
	out, err := r.Run.Run(ctx, "systemctl", "is-active", unit+".service")
	return strings.TrimSpace(string(out)) == "active", err
}

// ufwFiles reads ufw's world-readable settings: whether it's enabled and
// its default policy for incoming traffic. Its rules need root.
func (r *Reader) ufwFiles(ctx context.Context) (*Firewall, error) {
	fw := &Firewall{DockerUser: -1}
	if active, _ := r.isActive(ctx, "ufw"); active {
		fw.Tool = "ufw"
		enabled := kv(r.path("/etc/ufw/ufw.conf"))["ENABLED"]
		policy := kv(r.path("/etc/default/ufw"))["DEFAULT_INPUT_POLICY"]
		fw.InputPolicy = policy
		fw.Active = strings.EqualFold(enabled, "yes") && (policy == "DROP" || policy == "REJECT")
		return fw, nil
	}
	if active, _ := r.isActive(ctx, "firewalld"); active {
		fw.Tool, fw.Active = "firewalld", true
		return fw, nil
	}
	if active, _ := r.isActive(ctx, "nftables"); active {
		return nil, errors.New("nftables rules can only be read as root")
	}
	fw.Tool = "none"
	return fw, nil
}

func kv(path string) map[string]string {
	out := map[string]string{}
	b, err := os.ReadFile(path)
	if err != nil {
		return out
	}
	for _, line := range strings.Split(string(b), "\n") {
		if k, v, ok := strings.Cut(strings.TrimSpace(line), "="); ok && !strings.HasPrefix(k, "#") {
			out[strings.TrimSpace(k)] = strings.Trim(strings.TrimSpace(v), `"'`)
		}
	}
	return out
}

func missing(err error) bool {
	return errors.Is(err, exec.ErrNotFound) || errors.Is(err, fs.ErrNotExist)
}

func clip(s string, n int) string {
	if len(s) > n {
		return s[:n]
	}
	return s
}
