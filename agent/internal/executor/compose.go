// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// Compose deploys with the plain Docker Compose command line, for nodes
// without OpenMediaVault. It finds a container's project from the labels
// Docker Compose put on it and runs `docker compose pull` and `up -d` for
// that one service, with the project's own files. It never writes, edits or
// generates a compose file. Only projects whose files lie under one of
// Roots are accepted, so the owner decides which stacks Ops may touch.
type Compose struct {
	Run   Runner
	Roots []string // absolute, cleaned directories
	// Stat checks that a file exists; nil means os.Stat.
	Stat func(string) (os.FileInfo, error)
}

func (c *Compose) Name() string { return "compose" }

var reProject = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,62}$`)

// under reports whether path lies inside one of the roots.
func (c *Compose) under(path string) bool {
	for _, r := range c.Roots {
		if path == r || strings.HasPrefix(path, strings.TrimSuffix(r, "/")+"/") {
			return true
		}
	}
	return false
}

func cleanAbs(p string) bool { return filepath.IsAbs(p) && filepath.Clean(p) == p }

func (c *Compose) stat(p string) error {
	st := c.Stat
	if st == nil {
		st = os.Stat
	}
	fi, err := st(p)
	if err != nil {
		return err
	}
	if !fi.Mode().IsRegular() {
		return errors.New("not a regular file")
	}
	return nil
}

func (c *Compose) Resolve(ctx context.Context, container string) (Target, error) {
	in, err := dockerInspect(ctx, c.Run, container)
	if err != nil {
		return Target{}, err
	}
	l := in.Config.Labels
	project, service := l["com.docker.compose.project"], l["com.docker.compose.service"]
	files, dir := l["com.docker.compose.project.config_files"], l["com.docker.compose.project.working_dir"]
	if project == "" || service == "" || files == "" || dir == "" {
		return Target{}, unmanaged("%s was not started by docker compose, so Ops can't update it", container)
	}
	if !reProject.MatchString(project) || !reService.MatchString(service) {
		return Target{}, refuse("unexpected compose project or service name")
	}
	if !cleanAbs(dir) || !c.under(dir) {
		return Target{}, unmanaged("%s belongs to project %q in %s, which is outside the folders this executor may deploy (compose_roots)", container, project, dir)
	}
	var paths []string
	for _, f := range strings.Split(files, ",") {
		f = strings.TrimSpace(f)
		if !cleanAbs(f) || !c.under(f) {
			return Target{}, unmanaged("%s uses compose file %s, outside the folders this executor may deploy (compose_roots)", container, f)
		}
		if err := c.stat(f); err != nil {
			return Target{}, refuse("compose file %s of %s can't be read (%v); was it moved?", f, container, err)
		}
		paths = append(paths, f)
	}
	if len(paths) == 0 || len(paths) > 8 {
		return Target{}, refuse("unexpected compose file list for %s", container)
	}
	var envFiles []string
	if e := l["com.docker.compose.project.environment_file"]; e != "" {
		for _, f := range strings.Split(e, ",") {
			f = strings.TrimSpace(f)
			if !cleanAbs(f) || !c.under(f) {
				return Target{}, unmanaged("%s uses environment file %s, outside compose_roots", container, f)
			}
			envFiles = append(envFiles, f)
		}
	}
	if !reImageID.MatchString(in.Image) || !reRef.MatchString(in.Config.Image) {
		return Target{}, errors.New("unexpected image details from docker inspect")
	}
	return Target{
		Container: container, Stack: project, Path: paths[0], Service: service,
		ImageRef: in.Config.Image, ImageID: in.Image,
		Dir: dir, Files: paths, EnvFiles: envFiles,
	}, nil
}

// args builds the full docker compose command line for one action.
func (c *Compose) args(t Target, action string, dryRun bool) ([]string, error) {
	sub, err := composeArgs(action)
	if err != nil {
		return nil, err
	}
	if !reProject.MatchString(t.Stack) || !reService.MatchString(t.Service) || !cleanAbs(t.Dir) || len(t.Files) == 0 {
		return nil, refuse("incomplete compose target")
	}
	a := []string{"compose", "--project-name", t.Stack, "--project-directory", t.Dir}
	for _, f := range t.Files {
		a = append(a, "--file", f)
	}
	for _, f := range t.EnvFiles {
		a = append(a, "--env-file", f)
	}
	if dryRun {
		a = append(a, "--dry-run")
	}
	a = append(a, sub...)
	return append(a, "--", t.Service), nil
}

func (c *Compose) run(ctx context.Context, t Target, action string, dryRun bool) (string, error) {
	a, err := c.args(t, action, dryRun)
	if err != nil {
		return "", err
	}
	out, errb, err := c.Run.Run(ctx, "docker", a...)
	// Compose writes its progress to stderr.
	text := strings.TrimSpace(strings.TrimSpace(string(out)) + "\n" + strings.TrimSpace(string(errb)))
	if len(text) > MaxOutput {
		text = text[:MaxOutput]
	}
	if err != nil {
		if ctx.Err() != nil {
			return text, ctx.Err()
		}
		return text, fmt.Errorf("docker compose %s failed: %s", action, short(errb, 500))
	}
	return text, nil
}

// Preview shows the command and what compose would do, from --dry-run.
func (c *Compose) Preview(ctx context.Context, t Target, action string) (string, error) {
	a, err := c.args(t, action, false)
	if err != nil {
		return "", err
	}
	out, err := c.run(ctx, t, action, true)
	if err != nil {
		return "", err
	}
	cmd := "docker " + strings.Join(a, " ")
	if out == "" {
		return cmd, nil
	}
	return cmd + "\n" + out, nil
}

func (c *Compose) Pull(ctx context.Context, t Target) (string, error) {
	return c.run(ctx, t, "pull", false)
}

func (c *Compose) Up(ctx context.Context, t Target) (string, error) {
	return c.run(ctx, t, "up", false)
}

func (c *Compose) Recreate(ctx context.Context, t Target) (string, error) {
	return c.run(ctx, t, "recreate", false)
}

func (c *Compose) Followers(ctx context.Context, container string) ([]string, error) {
	return dockerFollowers(ctx, c.Run, container)
}

func (c *Compose) ImageID(ctx context.Context, ref string) (string, error) {
	return dockerImageID(ctx, c.Run, ref)
}

func (c *Compose) HasImage(ctx context.Context, id string) (bool, error) {
	return dockerHasImage(ctx, c.Run, id)
}

func (c *Compose) Tag(ctx context.Context, id, ref string) error {
	return dockerTag(ctx, c.Run, id, ref)
}

func (c *Compose) Untag(ctx context.Context, ref string) error {
	return dockerUntag(ctx, c.Run, ref)
}

// NewBackend builds the backend named in the config.
func (c *Compose) Health(ctx context.Context, container string) (string, string, error) {
	return dockerHealth(ctx, c.Run, container)
}

func (c *Compose) Control(ctx context.Context, t Target, verb string) (string, error) {
	return dockerControl(ctx, c.Run, verb, t.Container)
}

func NewBackend(cfg *Config, r Runner) Backend {
	if cfg.Backend == "none" {
		return None{}
	}
	if cfg.Backend == "compose" {
		return &Compose{Run: r, Roots: cfg.ComposeRoots}
	}
	if len(cfg.ComposeRoots) > 0 {
		return &Fallback{OMV: &OMV{Run: r}, Compose: &Compose{Run: r, Roots: cfg.ComposeRoots}}
	}
	return &OMV{Run: r}
}

// Fallback is OpenMediaVault first, then plain Docker Compose for
// containers OpenMediaVault doesn't manage whose project lies under the
// owner's compose_roots. Each container goes through the backend that
// resolved it (a Compose target carries its project folder).
type Fallback struct {
	OMV     Backend
	Compose *Compose
}

func (f *Fallback) Name() string { return "omv, then compose" }

func (f *Fallback) Resolve(ctx context.Context, container string) (Target, error) {
	t, err := f.OMV.Resolve(ctx, container)
	var r *Refusal
	if err == nil || !errors.As(err, &r) || !r.Unmanaged {
		return t, err
	}
	t, cerr := f.Compose.Resolve(ctx, container)
	if cerr == nil {
		return t, nil
	}
	var cr *Refusal
	if errors.As(cerr, &cr) && cr.Unmanaged {
		return Target{}, unmanaged("%s; plain Docker Compose can't either: %s", err.Error(), cerr.Error())
	}
	return Target{}, cerr
}

func (f *Fallback) pick(t Target) Backend {
	if t.Dir != "" {
		return f.Compose
	}
	return f.OMV
}

func (f *Fallback) Preview(ctx context.Context, t Target, action string) (string, error) {
	return f.pick(t).Preview(ctx, t, action)
}
func (f *Fallback) Pull(ctx context.Context, t Target) (string, error) { return f.pick(t).Pull(ctx, t) }
func (f *Fallback) Up(ctx context.Context, t Target) (string, error)   { return f.pick(t).Up(ctx, t) }
func (f *Fallback) Recreate(ctx context.Context, t Target) (string, error) {
	return f.pick(t).Recreate(ctx, t)
}
func (f *Fallback) Followers(ctx context.Context, container string) ([]string, error) {
	return f.OMV.Followers(ctx, container)
}
func (f *Fallback) Control(ctx context.Context, t Target, verb string) (string, error) {
	return f.pick(t).Control(ctx, t, verb)
}
func (f *Fallback) ImageID(ctx context.Context, ref string) (string, error) {
	return f.OMV.ImageID(ctx, ref)
}
func (f *Fallback) HasImage(ctx context.Context, id string) (bool, error) {
	return f.OMV.HasImage(ctx, id)
}
func (f *Fallback) Tag(ctx context.Context, id, ref string) error { return f.OMV.Tag(ctx, id, ref) }
func (f *Fallback) Untag(ctx context.Context, ref string) error   { return f.OMV.Untag(ctx, ref) }
func (f *Fallback) Health(ctx context.Context, container string) (string, string, error) {
	return f.OMV.Health(ctx, container)
}

// None is the backend of an executor on a node with no containers to
// update (a desktop without Docker, say): it refuses every container
// command, leaving host_report, wake, shutdown and reboot.
type None struct{}

var errNone = refuse("this executor has no deploy backend (backend none): it doesn't update or control containers")

func (None) Name() string                                            { return "none" }
func (None) Resolve(context.Context, string) (Target, error)         { return Target{}, errNone }
func (None) Preview(context.Context, Target, string) (string, error) { return "", errNone }
func (None) Pull(context.Context, Target) (string, error)            { return "", errNone }
func (None) Up(context.Context, Target) (string, error)              { return "", errNone }
func (None) ImageID(context.Context, string) (string, error)         { return "", errNone }
func (None) HasImage(context.Context, string) (bool, error)          { return false, errNone }
func (None) Tag(context.Context, string, string) error               { return errNone }
func (None) Untag(context.Context, string) error                     { return errNone }
func (None) Control(context.Context, Target, string) (string, error) { return "", errNone }
func (None) Health(context.Context, string) (string, string, error)  { return "", "", errNone }
func (None) Followers(context.Context, string) ([]string, error)     { return nil, errNone }
func (None) Recreate(context.Context, Target) (string, error)        { return "", errNone }
