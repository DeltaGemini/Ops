// SPDX-License-Identifier: AGPL-3.0-or-later

package scanner

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"time"
)

// Runner runs a program and returns its standard output and error. Tests
// replace it.
type Runner interface {
	Run(ctx context.Context, env []string, name string, args ...string) (stdout, stderr []byte, err error)
}

// ExecRunner runs real programs, with only the environment it is given.
type ExecRunner struct{}

func (ExecRunner) Run(ctx context.Context, env []string, name string, args ...string) ([]byte, []byte, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = env
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	err := cmd.Run()
	return out.Bytes(), errb.Bytes(), err
}

// Trivy runs the Trivy binary the helper container put in the shared
// volume (the official build, at the version you pinned). Each scan is a
// separate process with fixed arguments; nothing from the hub reaches the
// command line except an image reference that was checked first.
type Trivy struct {
	Binary   string        // path to trivy
	CacheDir string        // vulnerability database and layer cache
	TempDir  string        // scratch space
	Timeout  time.Duration // per scan
	Run      Runner
}

// refRE accepts registry/repository@sha256:<64 hex> only: the hub always
// sends a digest reference, and nothing else may reach the command line.
var refRE = regexp.MustCompile(`^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?/[a-z0-9]([a-z0-9._/-]*[a-z0-9])?@sha256:[0-9a-f]{64}$`)
var platformRE = regexp.MustCompile(`^linux/(amd64|arm64|arm(/v[5-8])?|386|ppc64le|s390x|riscv64)$`)

// passThrough are the worker's own variables Trivy also gets, so it can
// reach registries through the same proxy and trust the same CAs.
var passThrough = []string{"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
	"SSL_CERT_FILE", "SSL_CERT_DIR"}

func (t *Trivy) env() []string {
	env := t.baseEnv()
	for _, k := range passThrough {
		if v, ok := os.LookupEnv(k); ok {
			env = append(env, k+"="+v)
		}
	}
	return env
}

func (t *Trivy) baseEnv() []string {
	return []string{
		"HOME=" + t.TempDir,
		"TMPDIR=" + t.TempDir,
		// No update check and no usage statistics: Trivy contacts only the
		// registries it scans and its vulnerability database mirrors.
		"TRIVY_SKIP_VERSION_CHECK=true",
		"TRIVY_DISABLE_TELEMETRY=true",
		"TRIVY_NO_PROGRESS=true",
	}
}

type trivyVersion struct {
	Version         string `json:"Version"`
	VulnerabilityDB *struct {
		UpdatedAt string `json:"UpdatedAt"`
	} `json:"VulnerabilityDB"`
}

func (t *Trivy) Info(ctx context.Context) (Info, error) {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	out, errb, err := t.Run.Run(ctx, t.env(), t.Binary, "version", "--format", "json", "--cache-dir", t.CacheDir)
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, exec.ErrNotFound) {
		return Info{Name: "trivy"}, fmt.Errorf("no scanner at %s: the Trivy helper container copies it there; check that it ran", t.Binary)
	}
	if err != nil {
		return Info{Name: "trivy"}, fmt.Errorf("trivy version: %v %s", err, firstLine(errb))
	}
	var v trivyVersion
	if err := json.Unmarshal(out, &v); err != nil || v.Version == "" {
		return Info{Name: "trivy"}, errors.New("trivy version: unreadable answer")
	}
	info := Info{Name: "trivy", Version: strings.TrimPrefix(v.Version, "v")}
	if v.VulnerabilityDB != nil {
		info.DBUpdatedAt = v.VulnerabilityDB.UpdatedAt
	}
	return info, nil
}

type trivyReport struct {
	Metadata struct {
		OS *struct {
			Family string `json:"Family"`
			Name   string `json:"Name"`
		} `json:"OS"`
	} `json:"Metadata"`
	Results []struct {
		Class           string `json:"Class"`
		Type            string `json:"Type"`
		Vulnerabilities []struct {
			VulnerabilityID  string `json:"VulnerabilityID"`
			PkgName          string `json:"PkgName"`
			InstalledVersion string `json:"InstalledVersion"`
			FixedVersion     string `json:"FixedVersion"`
			Severity         string `json:"Severity"`
			Title            string `json:"Title"`
			PrimaryURL       string `json:"PrimaryURL"`
		} `json:"Vulnerabilities"`
	} `json:"Results"`
}

func (t *Trivy) Scan(ctx context.Context, job Job) Result {
	res := Result{Digest: job.Digest, Scanner: Info{Name: "trivy"}, Vulns: []Vuln{}}
	info, err := t.Info(ctx)
	if err != nil {
		res.Error = err.Error()
		return res
	}
	res.Scanner = info
	if Banned(info.Name, info.Version) {
		res.Error = fmt.Sprintf("trivy %s is a compromised release and must not be used", info.Version)
		return res
	}
	if !refRE.MatchString(job.Ref) || !strings.HasSuffix(job.Ref, "@"+job.Digest) {
		res.Error = "the hub sent an image reference this worker won't scan"
		return res
	}
	if !platformRE.MatchString(job.Platform) {
		res.Error = "the hub sent an unknown platform"
		return res
	}
	ctx, cancel := context.WithTimeout(ctx, t.Timeout+time.Minute)
	defer cancel()
	out, errb, err := t.Run.Run(ctx, t.env(), t.Binary,
		"image", "--quiet", "--format", "json", "--scanners", "vuln",
		// Straight from the registry: never through a Docker daemon.
		"--image-src", "remote", "--platform", job.Platform,
		"--cache-dir", t.CacheDir, "--timeout", t.Timeout.String(),
		"--", job.Ref)
	if err != nil {
		msg := firstLine(errb)
		if ctx.Err() != nil {
			msg = "the scan took too long"
		}
		res.Error = clip(strings.TrimSpace("trivy: "+msg), 480)
		return res
	}
	var report trivyReport
	if err := json.Unmarshal(out, &report); err != nil {
		res.Error = "trivy: unreadable report"
		return res
	}
	// The database may have been refreshed by the scan itself.
	if after, err := t.Info(ctx); err == nil {
		res.Scanner = after
	}
	var all []Vuln
	res.Checked = []string{}
	for _, r := range report.Results {
		if r.Class != "" && len(res.Checked) < 20 {
			what := clip(r.Class, 30)
			if r.Type != "" {
				what += " (" + clip(r.Type, 30) + ")"
			}
			if !slices.Contains(res.Checked, what) {
				res.Checked = append(res.Checked, what)
			}
		}
		for _, v := range r.Vulnerabilities {
			url := v.PrimaryURL
			if !strings.HasPrefix(url, "https://") {
				url = ""
			}
			all = append(all, Vuln{
				ID: clip(v.VulnerabilityID, 64), Severity: strings.ToLower(v.Severity),
				Package: clip(v.PkgName, 200), Installed: clip(v.InstalledVersion, 120),
				Fixed: clip(v.FixedVersion, 200), Title: clip(v.Title, 300), URL: clip(url, 300),
			})
		}
	}
	res.Counts, res.Fixable, res.Kernel, res.Vulns, res.Packages = summarise(all)
	if report.Metadata.OS != nil {
		res.OS = clip(strings.TrimSpace(report.Metadata.OS.Family+" "+report.Metadata.OS.Name), 80)
	}
	res.OK = true
	return res
}

func firstLine(b []byte) string {
	s := strings.TrimSpace(string(b))
	// Trivy logs several lines; the last error line says what went wrong.
	lines := strings.Split(s, "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		if strings.Contains(lines[i], "FATAL") || strings.Contains(lines[i], "ERROR") || strings.Contains(lines[i], "error") {
			return clip(strings.TrimSpace(lines[i]), 400)
		}
	}
	if len(lines) > 0 {
		return clip(strings.TrimSpace(lines[len(lines)-1]), 400)
	}
	return ""
}
