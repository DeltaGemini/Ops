// SPDX-License-Identifier: AGPL-3.0-or-later

package metrics

import (
	"bufio"
	"context"
	"errors"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Host reads CPU, memory, load, disks, temperatures and fans straight from
// the kernel (/proc and /sys), so Glances is optional. It only reads files;
// it runs no programs and needs no extra privileges.
//
// In a container, /proc/stat, /proc/meminfo, /proc/loadavg and /sys/class
// show the host's values. Disks are the mounts under Root: the owner mounts
// the host folders whose disks Ops should show there (for example the host's
// / at /host), and they are reported under their host paths.
type Host struct {
	Proc string // default /proc
	Sys  string // default /sys
	Root string // where host folders are mounted in a container; "/" natively
	// Statfs reads a filesystem's size; nil means syscall.Statfs.
	Statfs func(path string) (total, free, avail uint64, err error)
	// IsDir reports whether path is a directory; nil means os.Stat.
	IsDir func(path string) bool
	// Wait is how long the first CPU reading waits between its two samples.
	Wait time.Duration

	mu   sync.Mutex
	prev *cpuSample
}

func (h *Host) Name() string { return "host" }

func (h *Host) proc(p string) string {
	if h.Proc == "" {
		return filepath.Join("/proc", p)
	}
	return filepath.Join(h.Proc, p)
}

func (h *Host) sys(p string) string {
	if h.Sys == "" {
		return filepath.Join("/sys", p)
	}
	return filepath.Join(h.Sys, p)
}

func (h *Host) Collect(ctx context.Context, m *Metrics) error {
	cpu, err := h.cpu(ctx)
	if err != nil {
		return err
	}
	m.CPU = ptr(round(cpu, 1))
	if total, used, ok := h.memory(); ok {
		m.MemTotal, m.MemUsed = total, used
		m.MemPercent = ptr(round(float64(used)/float64(total)*100, 1))
	}
	if l, ok := h.load(); ok {
		m.Load1 = ptr(round(l, 2))
	}
	m.Disks = append(m.Disks, h.disks()...)
	temps, fans := h.sensors()
	m.Temps = append(m.Temps, temps...)
	m.Fans = append(m.Fans, fans...)
	return nil
}

// --- CPU ---------------------------------------------------------------------

type cpuSample struct{ busy, total uint64 }

func (h *Host) sample() (cpuSample, error) {
	f, err := os.Open(h.proc("stat"))
	if err != nil {
		return cpuSample{}, err
	}
	defer f.Close()
	line, err := bufio.NewReader(f).ReadString('\n')
	if err != nil && line == "" {
		return cpuSample{}, err
	}
	fields := strings.Fields(line)
	if len(fields) < 5 || fields[0] != "cpu" {
		return cpuSample{}, errors.New("unexpected /proc/stat")
	}
	// user nice system idle iowait irq softirq steal; guest time is already
	// counted in user and nice.
	var s cpuSample
	for i, v := range fields[1:] {
		if i >= 8 {
			break
		}
		n, err := strconv.ParseUint(v, 10, 64)
		if err != nil {
			return cpuSample{}, errors.New("unexpected /proc/stat")
		}
		s.total += n
		if i != 3 && i != 4 { // idle and iowait
			s.busy += n
		}
	}
	return s, nil
}

// cpu returns the busy share of all cores since the last reading. The first
// reading takes two samples a moment apart.
func (h *Host) cpu(ctx context.Context) (float64, error) {
	h.mu.Lock()
	prev := h.prev
	h.mu.Unlock()
	if prev == nil {
		first, err := h.sample()
		if err != nil {
			return 0, err
		}
		wait := h.Wait
		if wait <= 0 {
			wait = 500 * time.Millisecond
		}
		select {
		case <-ctx.Done():
			return 0, ctx.Err()
		case <-time.After(wait):
		}
		prev = &first
	}
	now, err := h.sample()
	if err != nil {
		return 0, err
	}
	h.mu.Lock()
	h.prev = &now
	h.mu.Unlock()
	if now.total <= prev.total || now.busy < prev.busy {
		return 0, nil
	}
	v := float64(now.busy-prev.busy) / float64(now.total-prev.total) * 100
	if v < 0 {
		v = 0
	}
	if v > 100 {
		v = 100
	}
	return v, nil
}

// --- memory and load -------------------------------------------------------------

func (h *Host) memory() (total, used uint64, ok bool) {
	b, err := os.ReadFile(h.proc("meminfo"))
	if err != nil {
		return 0, 0, false
	}
	vals := map[string]uint64{}
	for _, line := range strings.Split(string(b), "\n") {
		f := strings.Fields(line)
		if len(f) >= 2 {
			if n, err := strconv.ParseUint(f[1], 10, 64); err == nil {
				vals[strings.TrimSuffix(f[0], ":")] = n * 1024
			}
		}
	}
	total, avail := vals["MemTotal"], vals["MemAvailable"]
	if total == 0 || avail > total {
		return 0, 0, false
	}
	return total, total - avail, true
}

func (h *Host) load() (float64, bool) {
	b, err := os.ReadFile(h.proc("loadavg"))
	if err != nil {
		return 0, false
	}
	f := strings.Fields(string(b))
	if len(f) == 0 {
		return 0, false
	}
	v, err := strconv.ParseFloat(f[0], 64)
	return v, err == nil && finite(v)
}

// --- disks -------------------------------------------------------------------------

type mountEntry struct {
	dev, mount, fsType, source string
}

// unescape decodes the octal escapes mountinfo uses for spaces and the like.
func unescape(s string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			if n, err := strconv.ParseUint(s[i+1:i+4], 8, 8); err == nil {
				b.WriteByte(byte(n))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

func parseMountinfo(text string) []mountEntry {
	var out []mountEntry
	for _, line := range strings.Split(text, "\n") {
		f := strings.Fields(line)
		sep := -1
		for i, v := range f {
			if v == "-" {
				sep = i
				break
			}
		}
		if sep < 6 || len(f) < sep+3 {
			continue
		}
		out = append(out, mountEntry{dev: f[2], mount: unescape(f[4]), fsType: f[sep+1], source: unescape(f[sep+2])})
	}
	return out
}

func (h *Host) root() string {
	r := filepath.Clean(h.Root)
	if h.Root == "" || r == "." {
		return "/"
	}
	return r
}

// hostPath maps a mount point seen here to the host's path, or "" when it
// isn't a host folder Ops should show.
func (h *Host) hostPath(mount string) string {
	r := h.root()
	if r == "/" {
		return mount
	}
	if mount == r {
		return "/"
	}
	if strings.HasPrefix(mount, r+"/") {
		return strings.TrimPrefix(mount, r)
	}
	return ""
}

func (h *Host) statfs(path string) (total, free, avail uint64, err error) {
	if h.Statfs != nil {
		return h.Statfs(path)
	}
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, 0, 0, err
	}
	bs := uint64(st.Bsize)
	return st.Blocks * bs, st.Bfree * bs, st.Bavail * bs, nil
}

func (h *Host) isDir(path string) bool {
	if h.IsDir != nil {
		return h.IsDir(path)
	}
	fi, err := os.Stat(path)
	return err == nil && fi.IsDir()
}

func (h *Host) disks() []Disk {
	b, err := os.ReadFile(h.proc("self/mountinfo"))
	if err != nil {
		return nil
	}
	byDev := map[string]int{}
	var out []Disk
	for _, e := range parseMountinfo(string(b)) {
		if skipFS[e.fsType] || strings.HasPrefix(e.fsType, "fuse.") && e.fsType != "fuse.mergerfs" {
			continue
		}
		mount := h.hostPath(e.mount)
		if mount == "" || dockerFileMounts[mount] {
			continue
		}
		skip := false
		for _, p := range skipMountPrefixes {
			if mount == p || strings.HasPrefix(mount, p+"/") {
				skip = true
			}
		}
		// Files bind-mounted into the container (os-release and friends)
		// aren't disks.
		if skip || !h.isDir(e.mount) {
			continue
		}
		total, free, avail, err := h.statfs(e.mount)
		if err != nil || total == 0 {
			continue
		}
		used := total - free
		pct := 0.0
		if used+avail > 0 { // as df: share of what non-root users can use
			pct = float64(used) / float64(used+avail) * 100
		}
		d := Disk{Mount: mount, Device: e.source, FSType: e.fsType, Total: total, Used: used, Percent: round(pct, 1)}
		if i, ok := byDev[e.dev]; ok {
			if better(mount, out[i].Mount) {
				out[i] = d
			}
			continue
		}
		byDev[e.dev] = len(out)
		out = append(out, d)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Mount < out[j].Mount })
	return out
}

// --- sensors -------------------------------------------------------------------------

func readTrim(path string) (string, bool) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", false
	}
	return strings.TrimSpace(string(b)), true
}

func readMilli(path string) (float64, bool) {
	s, ok := readTrim(path)
	if !ok {
		return 0, false
	}
	n, err := strconv.ParseFloat(s, 64)
	if err != nil || !finite(n) {
		return 0, false
	}
	return n / 1000, true
}

// sensorIndex returns N for names like temp3_input.
func sensorIndex(name, kind string) (int, bool) {
	s := strings.TrimSuffix(strings.TrimPrefix(name, kind), "_input")
	n, err := strconv.Atoi(s)
	return n, err == nil && n > 0
}

func (h *Host) sensors() (temps, fans []Reading) {
	chips, _ := filepath.Glob(h.sys("class/hwmon/hwmon*"))
	sort.Strings(chips)
	for _, chip := range chips {
		name, _ := readTrim(filepath.Join(chip, "name"))
		if name == "" {
			name = filepath.Base(chip)
		}
		inputs, _ := filepath.Glob(filepath.Join(chip, "temp*_input"))
		sort.Strings(inputs)
		for _, in := range inputs {
			n, ok := sensorIndex(filepath.Base(in), "temp")
			if !ok {
				continue
			}
			v, ok := readMilli(in)
			if !ok || v <= -50 || v >= 200 { // unplugged probes report nonsense
				continue
			}
			base := filepath.Join(chip, "temp"+strconv.Itoa(n))
			label, _ := readTrim(base + "_label")
			if label == "" {
				label = name + " " + strconv.Itoa(n-1)
			}
			max, ok := readMilli(base + "_crit")
			if !ok || max <= 0 || max >= 200 {
				max, ok = readMilli(base + "_max")
				if !ok || max <= 0 || max >= 200 {
					max = 0
				}
			}
			temps = append(temps, Reading{Label: label, Value: round(v, 1), Unit: "C", Max: round(max, 1)})
		}
		fanInputs, _ := filepath.Glob(filepath.Join(chip, "fan*_input"))
		sort.Strings(fanInputs)
		for _, in := range fanInputs {
			n, ok := sensorIndex(filepath.Base(in), "fan")
			if !ok {
				continue
			}
			s, ok := readTrim(in)
			v, err := strconv.ParseFloat(s, 64)
			if !ok || err != nil || !finite(v) || v < 0 {
				continue
			}
			label, _ := readTrim(filepath.Join(chip, "fan"+strconv.Itoa(n)+"_label"))
			if label == "" {
				label = name + " fan" + strconv.Itoa(n)
			}
			fans = append(fans, Reading{Label: label, Value: round(v, 0), Unit: "rpm"})
		}
	}
	if len(temps) > 0 {
		return temps, fans
	}
	// Some boards expose temperatures only as thermal zones.
	zones, _ := filepath.Glob(h.sys("class/thermal/thermal_zone*"))
	sort.Strings(zones)
	for _, z := range zones {
		v, ok := readMilli(filepath.Join(z, "temp"))
		if !ok || v <= -50 || v >= 200 {
			continue
		}
		label, _ := readTrim(filepath.Join(z, "type"))
		if label == "" {
			label = filepath.Base(z)
		}
		temps = append(temps, Reading{Label: label, Value: round(v, 1), Unit: "C"})
	}
	return temps, fans
}

// --- Glances first, the host as fallback ------------------------------------------

// Fallback uses Primary and, when it fails, Backup. The source reported to
// the hub is whichever answered.
type Fallback struct {
	Primary, Backup Adapter
	used            string
}

func (f *Fallback) Name() string {
	if f.used != "" {
		return f.used
	}
	return f.Primary.Name()
}

func (f *Fallback) Collect(ctx context.Context, m *Metrics) error {
	before := *m
	err := f.Primary.Collect(ctx, m)
	if err == nil {
		f.used = f.Primary.Name()
		return nil
	}
	*m = before
	if err2 := f.Backup.Collect(ctx, m); err2 != nil {
		*m = before
		f.used = ""
		return errors.New(err.Error() + "; " + f.Backup.Name() + ": " + err2.Error())
	}
	f.used = f.Backup.Name()
	return nil
}
