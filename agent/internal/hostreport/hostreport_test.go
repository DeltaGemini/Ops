// SPDX-License-Identifier: AGPL-3.0-or-later

package hostreport

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
	"testing"
	"time"
)

type fakeRun struct {
	out   map[string]string
	fail  map[string]error
	calls []string
}

func (f *fakeRun) Run(_ context.Context, name string, args ...string) ([]byte, error) {
	key := strings.TrimSpace(name + " " + strings.Join(args, " "))
	f.calls = append(f.calls, key)
	for k, err := range f.fail {
		if strings.HasPrefix(key, k) {
			return nil, err
		}
	}
	for k, v := range f.out {
		if strings.HasPrefix(key, k) {
			return []byte(v), nil
		}
	}
	return nil, errors.New("exit status 3")
}

func touch(t *testing.T, root, path, data string) {
	t.Helper()
	p := filepath.Join(root, path)
	os.MkdirAll(filepath.Dir(p), 0o755)
	if err := os.WriteFile(p, []byte(data), 0o644); err != nil {
		t.Fatal(err)
	}
}

var now = time.Unix(1_800_000_000, 0)

func TestExecutorReportOnDebian(t *testing.T) {
	root := t.TempDir()
	touch(t, root, "var/lib/dpkg/status", "")
	touch(t, root, "var/lib/apt/lists/deb.debian.org_debian_dists_trixie_InRelease", "")
	touch(t, root, "var/lib/apt/lists/deb.debian.org_debian_dists_trixie_main_binary-amd64_Packages.lz4", "")
	touch(t, root, "var/lib/apt/periodic/update-stamp", "")
	old := now.Add(-300 * 24 * time.Hour)
	os.Chtimes(filepath.Join(root, "var/lib/apt/lists/deb.debian.org_debian_dists_trixie_InRelease"), old, old)
	stamp := now.Add(-3 * time.Hour)
	os.Chtimes(filepath.Join(root, "var/lib/apt/periodic/update-stamp"), stamp, stamp)
	touch(t, root, "run/reboot-required", "")
	day := now.Add(-2 * 24 * time.Hour).Unix()
	hour := now.Add(-time.Hour).Unix()
	run := &fakeRun{out: map[string]string{
		"journalctl": strings.Join([]string{
			itoa(day) + ".1 node-a sshd[1]: Invalid user admin from 10.0.0.9 port 4242",
			itoa(day) + ".2 node-a sshd[1]: Failed password for invalid user admin from 10.0.0.9 port 4242 ssh2",
			itoa(hour) + ".0 node-a sshd[2]: Failed password for root from 198.51.100.7 port 1 ssh2",
			itoa(hour) + ".1 node-a sshd[2]: Accepted publickey for someone from 10.0.0.2 port 2 ssh2",
		}, "\n"),
		"apt-get indextargets": indextargets,
		"apt-get --simulate": "Inst libssl3t64 [3.5.1-1] (3.5.1-1+deb13u1 Debian-Security:13/stable-security [amd64])\n" +
			"Inst tzdata [2025a-1] (2025b-0+deb13u1 Debian:13.2/stable [all])\n" +
			"Conf tzdata (2025b-0+deb13u1 Debian:13.2/stable [all])\n",
		"iptables -S INPUT":       "-P INPUT ACCEPT\n-A INPUT -s 10.0.0.0/24 -p tcp --dport 53 -j ACCEPT\n",
		"iptables -S DOCKER-USER": "-N DOCKER-USER\n",
		"ip6tables -S INPUT":      "-P INPUT ACCEPT\n",
		"smartctl --scan-open":    smartScanJSON,
		"smartctl --json --info --health --attributes --device=sat /dev/sda": smartATA,
	}}
	r := &Reader{Run: run, Root: root, Source: "executor", AsRoot: true, Now: func() time.Time { return now }}
	rep := r.Read(context.Background())
	if len(rep.Problems) != 0 {
		t.Fatalf("problems: %v", rep.Problems)
	}
	want := &SSH{Failed24h: 1, Failed7d: 2, InvalidUsers: 1,
		Sources: []Source{{"10.0.0.9", 2}, {"198.51.100.7", 1}}}
	if !reflect.DeepEqual(rep.SSH, want) {
		t.Fatalf("ssh %+v", rep.SSH)
	}
	u := rep.Updates
	if u.Manager != "apt" || u.Pending != 2 || u.Security != 1 || u.Packages[0] != "libssl3t64" ||
		u.ListsAt != float64(stamp.Unix()) {
		t.Fatalf("updates %+v", u)
	}
	if !reflect.DeepEqual(u.Unread, []string{"http://security.debian.org/debian-security trixie-security"}) {
		t.Fatalf("unread %v", u.Unread)
	}
	fw := rep.Firewall
	if fw.Tool != "iptables" || fw.Active || fw.InputPolicy != "ACCEPT" || fw.InputRules != 1 || fw.DockerUser != 0 {
		t.Fatalf("firewall %+v", fw)
	}
	if !rep.RebootRequired {
		t.Fatal("reboot-required not noticed")
	}
}

// Two architectures of one source (one list is enough), an optional
// target, and a source with no list at all.
const indextargets = `Filename: /var/lib/apt/lists/deb.debian.org_debian_dists_trixie_main_binary-amd64_Packages
Optional: no
Release: trixie
Site: http://deb.debian.org/debian

Filename: /var/lib/apt/lists/deb.debian.org_debian_dists_trixie_main_binary-armhf_Packages
Optional: no
Release: trixie
Site: http://deb.debian.org/debian

Filename: /var/lib/apt/lists/deb.debian.org_debian_dists_trixie_main_binary-all_Packages
Optional: yes
Release: trixie
Site: http://deb.debian.org/debian

Filename: /var/lib/apt/lists/security.debian.org_debian-security_dists_trixie-security_main_binary-amd64_Packages
Optional: no
Release: trixie-security
Site: http://security.debian.org/debian-security
`

func TestChainSeesUfwStyleRules(t *testing.T) {
	p, n, blocks := chain("-P INPUT DROP\n-A INPUT -j ufw-before-input\n", "INPUT")
	if p != "DROP" || n != 1 || !blocks {
		t.Fatal(p, n, blocks)
	}
	if _, _, blocks := chain("-P INPUT ACCEPT\n-A INPUT -p tcp -j ACCEPT\n", "INPUT"); blocks {
		t.Fatal("an ACCEPT-only chain blocks nothing")
	}
}

func TestAgentReportOnArch(t *testing.T) {
	root := t.TempDir()
	os.MkdirAll(filepath.Join(root, "var/lib/pacman/local"), 0o755)
	touch(t, root, "var/log/pacman.log",
		"[2026-11-25T19:26:40+0100] [PACMAN] starting full system upgrade\n[2026-11-25T19:30:00+0100] [ALPM] upgraded x\n")
	touch(t, root, "etc/ufw/ufw.conf", "# comment\nENABLED=yes\n")
	touch(t, root, "etc/default/ufw", "DEFAULT_INPUT_POLICY=\"DROP\"\n")
	run := &fakeRun{
		out: map[string]string{
			"checkupdates":                  "linux 6.17.1-1 -> 6.17.2-1\nmesa 25.2.1-1 -> 25.2.2-1\n",
			"systemctl is-active ufw":       "active\n",
			"systemctl is-active firewalld": "inactive\n",
		},
		fail: map[string]error{"journalctl": errors.New("exit status 1")},
	}
	r := &Reader{Run: run, Root: root, Source: "agent", Now: func() time.Time { return now }}
	rep := r.Read(context.Background())
	if rep.SSH != nil || len(rep.Problems) != 1 || !strings.Contains(rep.Problems[0], "systemd-journal") {
		t.Fatalf("%+v", rep)
	}
	u := rep.Updates
	if u.Manager != "pacman" || u.Pending != 2 || u.UpgradedAt == 0 || !reflect.DeepEqual(u.Packages, []string{"linux", "mesa"}) {
		t.Fatalf("updates %+v", u)
	}
	if fw := rep.Firewall; fw.Tool != "ufw" || !fw.Active || fw.InputPolicy != "DROP" {
		t.Fatalf("firewall %+v", fw)
	}
	for _, c := range run.calls {
		if strings.HasPrefix(c, "iptables") {
			t.Fatal("the agent must not try iptables")
		}
	}
}

func TestNoUpdatesAndMissingTools(t *testing.T) {
	root := t.TempDir()
	os.MkdirAll(filepath.Join(root, "var/lib/pacman/local"), 0o755)
	exit2 := exec.Command("sh", "-c", "exit 2").Run()
	run := &fakeRun{fail: map[string]error{"checkupdates": exit2, "journalctl": exec.ErrNotFound}}
	r := &Reader{Run: run, Root: root, Now: func() time.Time { return now }}
	rep := r.Read(context.Background())
	if rep.Updates == nil || rep.Updates.Pending != 0 {
		t.Fatalf("exit 2 means nothing to update: %+v %v", rep.Updates, rep.Problems)
	}
	if !strings.Contains(strings.Join(rep.Problems, ";"), "journalctl isn't available") {
		t.Fatalf("%v", rep.Problems)
	}
}

func itoa(n int64) string { return strconv.FormatInt(n, 10) }

const smartScanJSON = `{"devices": [
  {"name": "/dev/sda", "type": "sat"},
  {"name": "/dev/nvme0", "type": "nvme"},
  {"name": "/dev/sdb; rm -rf /", "type": "sat"}
]}`

const smartATA = `{"smartctl": {"exit_status": 0}, "model_name": "Example Disk 4TB",
  "smart_status": {"passed": true},
  "ata_smart_attributes": {"table": [
    {"id": 5, "raw": {"value": 8}}, {"id": 197, "raw": {"value": 0}}, {"id": 198, "raw": {"value": 0}}
  ]},
  "temperature": {"current": 36}, "power_on_time": {"hours": 21000}}`

func TestDisks(t *testing.T) {
	run := &fakeRun{out: map[string]string{
		"smartctl --scan-open": smartScanJSON,
		"smartctl --json --info --health --attributes --device=sat /dev/sda": smartATA,
		"smartctl --json --info --health --attributes --device=nvme /dev/nvme0": `{"smartctl": {"exit_status": 4},
		  "model_name": "Example NVMe", "smart_status": {"passed": false},
		  "nvme_smart_health_information_log": {"critical_warning": 4, "percentage_used": 97, "media_errors": 2}}`,
	}}
	r := &Reader{Run: run, Root: t.TempDir(), AsRoot: true}
	disks, err := r.disks(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if len(disks) != 2 {
		t.Fatalf("want 2 disks (the odd device name skipped), got %+v", disks)
	}
	a, n := disks[0], disks[1]
	if a.Model != "Example Disk 4TB" || a.Passed == nil || !*a.Passed || a.Reallocated != 8 || a.Pending != 0 ||
		a.TempC != 36 || a.PowerOnHours != 21000 || a.MediaErrors != -1 {
		t.Fatalf("ata %+v", a)
	}
	if n.Passed == nil || *n.Passed || n.PercentUsed != 97 || n.MediaErrors != 2 || n.CriticalWarning != 4 ||
		n.Reallocated != -1 {
		t.Fatalf("nvme %+v", n)
	}
	for _, c := range run.calls {
		if strings.Contains(c, "rm -rf") {
			t.Fatalf("ran %q", c)
		}
	}
}

func TestDiskBehindAUSBAdapter(t *testing.T) {
	run := &fakeRun{out: map[string]string{
		"smartctl --scan-open": `{"devices": [{"name": "/dev/sda", "type": "sat"}]}`,
		"smartctl --json --info --health --attributes --device=sat /dev/sda": `{"smartctl": {"exit_status": 2,
		  "messages": [{"string": "Read Device Identity failed: scsi error unsupported field in scsi command", "severity": "error"}]}}`,
	}}
	r := &Reader{Run: run, Root: t.TempDir(), AsRoot: true}
	disks, _ := r.disks(context.Background())
	if len(disks) != 1 || !strings.Contains(disks[0].Error, "Read Device Identity failed") || disks[0].Passed != nil {
		t.Fatalf("%+v", disks)
	}
}

func TestNoSmartctl(t *testing.T) {
	run := &fakeRun{fail: map[string]error{"smartctl": exec.ErrNotFound}}
	r := &Reader{Run: run, Root: t.TempDir(), AsRoot: true}
	if _, err := r.disks(context.Background()); err == nil || !strings.Contains(err.Error(), "smartmontools") {
		t.Fatalf("err %v", err)
	}
	// Without root nothing is tried.
	r.AsRoot = false
	run.calls = nil
	rep := r.Read(context.Background())
	for _, c := range run.calls {
		if strings.HasPrefix(c, "smartctl") {
			t.Fatal("smartctl run without root")
		}
	}
	if rep.Disks != nil {
		t.Fatal("disks without root")
	}
}
