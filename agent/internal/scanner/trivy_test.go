// SPDX-License-Identifier: AGPL-3.0-or-later

package scanner

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

const digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

type fakeRunner struct {
	version string
	report  string
	fail    bool
	calls   [][]string
	env     []string
}

func (f *fakeRunner) Run(_ context.Context, env []string, name string, args ...string) ([]byte, []byte, error) {
	f.calls = append(f.calls, append([]string{name}, args...))
	f.env = env
	if args[0] == "version" {
		return []byte(`{"Version":"` + f.version + `","VulnerabilityDB":{"UpdatedAt":"2026-12-03T00:00:00Z"}}`), nil, nil
	}
	if f.fail {
		return nil, []byte("2026-12-03T01:00:00Z\tINFO\tstarting\n2026-12-03T01:00:01Z\tFATAL\tunable to find the image\n"), errors.New("exit status 1")
	}
	return []byte(f.report), nil, nil
}

const report = `{"Metadata":{"OS":{"Family":"debian","Name":"12.8"}},"Results":[
 {"Target":"debian","Vulnerabilities":[
  {"VulnerabilityID":"CVE-2026-0002","PkgName":"zlib","InstalledVersion":"1.2","Severity":"HIGH","Title":"t"},
  {"VulnerabilityID":"CVE-2026-0001","PkgName":"openssl","InstalledVersion":"3.0.1","FixedVersion":"3.0.2","Severity":"CRITICAL","PrimaryURL":"https://example.com/1"},
  {"VulnerabilityID":"CVE-2026-0003","PkgName":"zlib","InstalledVersion":"1.2","FixedVersion":"1.3","Severity":"HIGH","PrimaryURL":"http://insecure"},
  {"VulnerabilityID":"CVE-2026-0003","PkgName":"zlib","InstalledVersion":"1.2","FixedVersion":"1.3","Severity":"HIGH"},
  {"VulnerabilityID":"CVE-2026-0004","PkgName":"x","Severity":"MEDIUM"},
  {"VulnerabilityID":"CVE-2026-0005","PkgName":"y","Severity":"UNKNOWN"}]},
 {"Target":"app","Vulnerabilities":null}]}`

func trivy(r Runner) *Trivy {
	return &Trivy{Binary: "/usr/local/bin/trivy", CacheDir: "/cache", TempDir: "/cache/tmp", Timeout: 10 * time.Minute, Run: r}
}

var job = Job{Digest: digest, Ref: "docker.io/library/nginx@" + digest, Platform: "linux/arm64", Image: "nginx:1.27"}

func TestScanParsesAndSummarises(t *testing.T) {
	r := &fakeRunner{version: "0.76.2", report: report}
	res := trivy(r).Scan(context.Background(), job)
	if !res.OK || res.Error != "" {
		t.Fatalf("scan failed: %+v", res)
	}
	if res.Counts != (Counts{Critical: 1, High: 2, Medium: 1, Unknown: 1}) || res.Fixable != (Counts{Critical: 1, High: 1}) {
		t.Fatalf("counts %+v fixable %+v", res.Counts, res.Fixable)
	}
	var ids []string
	for _, v := range res.Vulns {
		ids = append(ids, v.ID)
	}
	if !slices.Equal(ids, []string{"CVE-2026-0001", "CVE-2026-0003", "CVE-2026-0002"}) {
		t.Fatalf("listed %v", ids)
	}
	if res.Vulns[1].URL != "" || res.Vulns[0].URL != "https://example.com/1" {
		t.Fatal("only https links are kept")
	}
	if res.OS != "debian 12.8" || res.Scanner.Version != "0.76.2" || res.Scanner.DBUpdatedAt == "" {
		t.Fatalf("metadata %+v", res)
	}
	scan := r.calls[1]
	want := []string{"/usr/local/bin/trivy", "image", "--quiet", "--format", "json", "--scanners", "vuln",
		"--image-src", "remote", "--platform", "linux/arm64", "--cache-dir", "/cache", "--timeout", "10m0s",
		"--", job.Ref}
	if !slices.Equal(scan, want) {
		t.Fatalf("command\n got %v\nwant %v", scan, want)
	}
	env := strings.Join(r.env, " ")
	if !strings.Contains(env, "TRIVY_DISABLE_TELEMETRY=true") || !strings.Contains(env, "TRIVY_SKIP_VERSION_CHECK=true") {
		t.Fatalf("telemetry and version checks must be off: %v", r.env)
	}
}

func TestScanRefusesOddReferences(t *testing.T) {
	for _, j := range []Job{
		{Digest: digest, Ref: "nginx:latest", Platform: "linux/amd64"},
		{Digest: digest, Ref: "--config=/etc/passwd@" + digest, Platform: "linux/amd64"},
		{Digest: digest, Ref: "docker.io/library/nginx@sha256:" + strings.Repeat("b", 64), Platform: "linux/amd64"},
		{Digest: digest, Ref: job.Ref, Platform: "windows/amd64"},
	} {
		r := &fakeRunner{version: "0.76.2", report: report}
		res := trivy(r).Scan(context.Background(), j)
		if res.OK || len(r.calls) != 1 {
			t.Fatalf("%+v should have been refused without running a scan", j)
		}
	}
}

func TestBannedReleasesNeverScan(t *testing.T) {
	for _, v := range []string{"0.69.4", "v0.69.5", "0.69.6"} {
		r := &fakeRunner{version: v, report: report}
		res := trivy(r).Scan(context.Background(), job)
		if res.OK || !strings.Contains(res.Error, "compromised") || len(r.calls) != 1 {
			t.Fatalf("%s: %+v", v, res)
		}
	}
	if Banned("trivy", "0.76.2") || !Banned("Trivy", "0.69.4") {
		t.Fatal("Banned")
	}
}

func TestNoVulnerabilitiesIsAnEmptyList(t *testing.T) {
	res := trivy(&fakeRunner{version: "0.76.2", report: `{"Results":[]}`}).Scan(context.Background(), job)
	b, _ := json.Marshal(res)
	if !res.OK || !strings.Contains(string(b), `"vulns":[]`) {
		t.Fatalf("%s", b)
	}
	failed := trivy(&fakeRunner{version: "0.76.2", fail: true}).Scan(context.Background(), job)
	if b, _ := json.Marshal(failed); !strings.Contains(string(b), `"vulns":[]`) {
		t.Fatalf("%s", b)
	}
}

func TestScanErrorsKeepTheReason(t *testing.T) {
	res := trivy(&fakeRunner{version: "0.76.2", fail: true}).Scan(context.Background(), job)
	if res.OK || !strings.Contains(res.Error, "unable to find the image") {
		t.Fatalf("%+v", res)
	}
}

func TestClipKeepsUTF8Whole(t *testing.T) {
	if got := clip("aé", 2); got != "a" {
		t.Fatalf("got %q", got)
	}
}

func TestAMissingScannerSaysWhere(t *testing.T) {
	tr := &Trivy{Binary: "/nonexistent/trivy", CacheDir: t.TempDir(), TempDir: t.TempDir(), Timeout: time.Minute, Run: ExecRunner{}}
	_, err := tr.Info(context.Background())
	if err == nil || !strings.Contains(err.Error(), "Trivy helper container") {
		t.Fatalf("%v", err)
	}
}

func TestProxySettingsArePassedOn(t *testing.T) {
	t.Setenv("HTTPS_PROXY", "http://192.0.2.1:3128")
	t.Setenv("OPS_SECRET_THING", "x")
	env := strings.Join(trivy(&fakeRunner{}).env(), " ")
	if !strings.Contains(env, "HTTPS_PROXY=http://192.0.2.1:3128") || strings.Contains(env, "OPS_SECRET_THING") {
		t.Fatalf("%s", env)
	}
}

const splitReport = `{"Metadata":{"OS":{"Family":"debian","Name":"12.8"}},"Results":[
 {"Target":"img (debian 12.8)","Class":"os-pkgs","Type":"debian","Vulnerabilities":[
  {"VulnerabilityID":"CVE-2026-1000","PkgName":"libauth","InstalledVersion":"1.20.1-2","FixedVersion":"1.20.1-2+deb12u3","Severity":"HIGH","Title":"krb5"},
  {"VulnerabilityID":"CVE-2026-1000","PkgName":"libgss","InstalledVersion":"1.20.1-2","FixedVersion":"1.20.1-2+deb12u3","Severity":"CRITICAL"},
  {"VulnerabilityID":"CVE-2026-1000","PkgName":"libcrypt","InstalledVersion":"1.20.1-2","FixedVersion":"1.20.1-2+deb12u3","Severity":"HIGH"},
  {"VulnerabilityID":"CVE-2026-2000","PkgName":"linux-libc-dev","InstalledVersion":"6.1.0","FixedVersion":"6.1.1","Severity":"CRITICAL"},
  {"VulnerabilityID":"CVE-2026-2001","PkgName":"linux-headers-6.1.0-amd64","InstalledVersion":"6.1.0","Severity":"HIGH"},
  {"VulnerabilityID":"CVE-2026-2002","PkgName":"linux-libc-dev","InstalledVersion":"6.1.0","Severity":"HIGH"},
  {"VulnerabilityID":"CVE-2026-2002","PkgName":"libc6","InstalledVersion":"2.36","Severity":"HIGH"}]},
 {"Target":"app/requirements.txt","Class":"lang-pkgs","Type":"pip","Vulnerabilities":null}]}`

func TestOneLinePerVulnerabilityAndKernelApart(t *testing.T) {
	res := trivy(&fakeRunner{version: "0.77.0", report: splitReport}).Scan(context.Background(), job)
	if !res.OK {
		t.Fatalf("%+v", res)
	}
	if res.Counts != (Counts{Critical: 1, High: 1}) || res.Fixable != (Counts{Critical: 1}) {
		t.Fatalf("counts %+v fixable %+v", res.Counts, res.Fixable)
	}
	if res.Kernel != (Counts{Critical: 1, High: 1}) {
		t.Fatalf("kernel %+v", res.Kernel)
	}
	if len(res.Vulns) != 2 {
		t.Fatalf("listed %+v", res.Vulns)
	}
	krb := res.Vulns[0]
	if krb.ID != "CVE-2026-1000" || krb.Severity != "critical" || krb.Package != "libauth, libgss, libcrypt" ||
		krb.Installed != "1.20.1-2" || krb.Fixed != "1.20.1-2+deb12u3" || krb.Title != "krb5" {
		t.Fatalf("merged %+v", krb)
	}
	// A vulnerability in a kernel package and an ordinary one lists only the ordinary one.
	if res.Vulns[1].ID != "CVE-2026-2002" || res.Vulns[1].Package != "libc6" {
		t.Fatalf("mixed %+v", res.Vulns[1])
	}
	if !slices.Equal(res.Checked, []string{"os-pkgs (debian)", "lang-pkgs (pip)"}) {
		t.Fatalf("checked %v", res.Checked)
	}
	want := []Package{
		{Name: "libauth, libgss, libcrypt", Installed: "1.20.1-2", Fixed: "1.20.1-2+deb12u3", Critical: 1, Fixable: 1},
		{Name: "libc6", Installed: "2.36", High: 1},
	}
	if !slices.Equal(res.Packages, want) {
		t.Fatalf("packages %+v", res.Packages)
	}
}

func TestPackageSummaryCoversMoreThanTheListed(t *testing.T) {
	var all []Vuln
	for i := range MaxListed + 50 {
		all = append(all, Vuln{ID: fmt.Sprintf("CVE-2026-%d", i), Severity: "high", Package: "chromium",
			Installed: "152", Fixed: fmt.Sprintf("15%d", 3+i%2)})
	}
	all = append(all, Vuln{ID: "CVE-2025-9", Severity: "critical", Package: "perl-base", Installed: "5.36"})
	_, _, _, listed, packages := summarise(all)
	if len(listed) != MaxListed {
		t.Fatalf("listed %d", len(listed))
	}
	if len(packages) != 2 || packages[0].Name != "perl-base" || packages[0].Fixable != 0 {
		t.Fatalf("packages %+v", packages)
	}
	if c := packages[1]; c.High != MaxListed+50 || c.Fixable != MaxListed+50 || c.Fixed != "153, 154" {
		t.Fatalf("chromium %+v", c)
	}
	var many []Vuln
	for i := range MaxPackages + 5 {
		many = append(many, Vuln{ID: fmt.Sprintf("CVE-%d", i), Severity: "high", Package: fmt.Sprintf("p%03d", i)})
	}
	if got := packageSummary(many); len(got) != MaxPackages || got[0].Name != "p000" {
		t.Fatalf("capped %d %+v", len(got), got[0])
	}
	if got := packageSummary(nil); got == nil || len(got) != 0 {
		t.Fatalf("empty summary should be an empty list, got %#v", got)
	}
}

func TestKernelPackages(t *testing.T) {
	for _, p := range []string{"linux-libc-dev", "linux-headers-6.1.0-28-amd64", "linux-image-6.1.0-28-arm64", "kernel-headers", "linux-api-headers"} {
		if !IsKernelPackage(p) {
			t.Errorf("%s should be a kernel package", p)
		}
	}
	for _, p := range []string{"libc6", "linux-pam", "util-linux", "libauth"} {
		if IsKernelPackage(p) {
			t.Errorf("%s is not a kernel package", p)
		}
	}
}

func TestNothingCheckableIsEmptyNotNull(t *testing.T) {
	res := trivy(&fakeRunner{version: "0.77.0", report: `{"Results":[]}`}).Scan(context.Background(), job)
	if b, _ := json.Marshal(res); !strings.Contains(string(b), `"checked":[]`) {
		t.Fatalf("%s", b)
	}
}
