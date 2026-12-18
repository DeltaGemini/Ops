// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// Runner runs one program with fixed arguments (never through a shell).
type Runner interface {
	Run(ctx context.Context, name string, args ...string) (stdout, stderr []byte, err error)
}

// ExecRunner runs real programs with a minimal environment.
type ExecRunner struct{}

func (ExecRunner) Run(ctx context.Context, name string, args ...string) ([]byte, []byte, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = []string{"PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C.UTF-8"}
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	err := cmd.Run()
	return out.Bytes(), errb.Bytes(), err
}

// Target is a container as the executor found it on this node.
type Target struct {
	Container string
	Stack     string // the backend's stack name (OpenMediaVault: the folder name)
	Path      string // the stack's compose file
	Service   string
	ImageRef  string // the image reference the container was created from
	ImageID   string // the image it runs
	// Plain Docker Compose only: the project folder, its compose files and
	// environment files, from the labels Compose put on the container.
	Dir      string
	Files    []string
	EnvFiles []string
}

// Backend deploys through the node's deploy tool. Only the executor calls
// it, with values it built itself.
type Backend interface {
	Name() string
	Resolve(ctx context.Context, container string) (Target, error)
	Preview(ctx context.Context, t Target, action string) (string, error)
	Pull(ctx context.Context, t Target) (string, error)
	Up(ctx context.Context, t Target) (string, error)
	ImageID(ctx context.Context, ref string) (string, error)
	// HasImage says whether Docker still has the image with this ID. A
	// running container can outlive its image (force-removed), and then
	// there is nothing to keep for a rollback.
	HasImage(ctx context.Context, imageID string) (bool, error)
	Tag(ctx context.Context, imageID, ref string) error
	// Untag removes one of Ops's own rollback tags
	// (ops-rollback/NAME:previous), never any other image or tag. Docker
	// deletes the image with it only when nothing else uses or names it.
	// A tag that is already gone counts as removed.
	Untag(ctx context.Context, ref string) error
	// Control starts, stops or restarts the container ("start", "stop" or
	// "restart"). It doesn't touch the compose file.
	Control(ctx context.Context, t Target, verb string) (string, error)
	// Health reports a container's state ("running", "exited", …) and its
	// health check's status ("healthy", "starting", "unhealthy", or "" for
	// none).
	Health(ctx context.Context, container string) (state, health string, err error)
	// Followers lists the containers that share this container's network
	// (network_mode container:<its id>, which is what compose's
	// service:<name> becomes). They lose their network when it is
	// recreated, so they are recreated after it.
	Followers(ctx context.Context, container string) ([]string, error)
	// Recreate recreates a container from its unchanged definition (compose
	// up -d --no-deps --force-recreate for its service), so it joins the
	// current container of the service whose network it shares.
	Recreate(ctx context.Context, t Target) (string, error)
}

var (
	reStack       = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$`)
	reService     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)
	reImageID     = regexp.MustCompile(`^sha256:[a-f0-9]{64}$`)
	reContainerID = regexp.MustCompile(`^[a-f0-9]{64}$`)
	reRef         = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$`)
	// What RollbackTag makes: the only tags Untag removes.
	reRollbackTag = regexp.MustCompile(`^ops-rollback/[a-z0-9][a-z0-9._-]{0,127}:previous$`)
)

func short(b []byte, n int) string {
	s := strings.TrimSpace(string(b))
	if len(s) > n {
		s = s[:n] + "…"
	}
	return s
}

// --- Docker (inspect, tag and rollback untag only) -------------------------------------------

type inspected struct {
	Name   string `json:"Name"`
	Image  string `json:"Image"`
	Config struct {
		Image  string            `json:"Image"`
		Labels map[string]string `json:"Labels"`
	} `json:"Config"`
}

func dockerInspect(ctx context.Context, r Runner, container string) (inspected, error) {
	out, errb, err := r.Run(ctx, "docker", "container", "inspect", "--", container)
	if err != nil {
		return inspected{}, refuse("container %q not found on this node (%s)", container, short(errb, 200))
	}
	var list []inspected
	if err := json.Unmarshal(out, &list); err != nil || len(list) != 1 {
		return inspected{}, errors.New("unexpected answer from docker inspect")
	}
	return list[0], nil
}

func dockerImageID(ctx context.Context, r Runner, ref string) (string, error) {
	if !reRef.MatchString(ref) {
		return "", refuse("bad image reference")
	}
	out, errb, err := r.Run(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", "--", ref)
	if err != nil {
		return "", fmt.Errorf("docker image inspect: %s", short(errb, 200))
	}
	id := strings.TrimSpace(string(out))
	if !reImageID.MatchString(id) {
		return "", errors.New("unexpected image id from docker")
	}
	return id, nil
}

func dockerHasImage(ctx context.Context, r Runner, id string) (bool, error) {
	if !reImageID.MatchString(id) {
		return false, refuse("bad image id")
	}
	_, errb, err := r.Run(ctx, "docker", "image", "inspect", "--format", "{{.Id}}", "--", id)
	if err == nil {
		return true, nil
	}
	if strings.Contains(strings.ToLower(string(errb)), "no such image") {
		return false, nil
	}
	return false, fmt.Errorf("docker image inspect: %s", short(errb, 200))
}

func dockerTag(ctx context.Context, r Runner, id, ref string) error {
	if !reImageID.MatchString(id) || !reRef.MatchString(ref) || strings.Contains(ref, "@") {
		return refuse("bad image id or reference for tagging")
	}
	_, errb, err := r.Run(ctx, "docker", "image", "tag", id, ref)
	if err != nil {
		return fmt.Errorf("docker image tag: %s", short(errb, 200))
	}
	return nil
}

// dockerUntag removes a rollback tag. Without --force, Docker refuses to
// delete an image a container still uses, and only untags an image that
// has other names.
func dockerUntag(ctx context.Context, r Runner, ref string) error {
	if !reRollbackTag.MatchString(ref) {
		return refuse("only Ops's own rollback tags can be removed")
	}
	_, errb, err := r.Run(ctx, "docker", "image", "rm", "--", ref)
	if err == nil || strings.Contains(strings.ToLower(string(errb)), "no such image") {
		return nil
	}
	return fmt.Errorf("docker image rm: %s", short(errb, 200))
}

// dockerHealth reads a container's state and health check status.
func dockerHealth(ctx context.Context, r Runner, container string) (string, string, error) {
	if !reContainer.MatchString(container) {
		return "", "", refuse("bad container name")
	}
	out, errb, err := r.Run(ctx, "docker", "container", "inspect", "--format",
		"{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", "--", container)
	if err != nil {
		return "", "", fmt.Errorf("docker container inspect: %s", short(errb, 200))
	}
	f := strings.Fields(string(out))
	switch len(f) {
	case 1:
		return f[0], "", nil
	case 2:
		return f[0], f[1], nil
	}
	return "", "", errors.New("unexpected answer from docker inspect")
}

// dockerControl runs `docker container start|stop|restart -- NAME`.
func dockerControl(ctx context.Context, r Runner, verb, container string) (string, error) {
	switch verb {
	case "start", "stop", "restart":
	default:
		return "", refuse("unknown container action %q", verb)
	}
	if !reContainer.MatchString(container) {
		return "", refuse("bad container name")
	}
	out, errb, err := r.Run(ctx, "docker", "container", verb, "--", container)
	text := strings.TrimSpace(string(out) + "\n" + string(errb))
	if err != nil {
		return text, fmt.Errorf("docker container %s: %s", verb, short(errb, 200))
	}
	return text, nil
}

// dockerFollowers lists the containers (running or not) whose network mode
// is container:<this container's id>.
func dockerFollowers(ctx context.Context, r Runner, container string) ([]string, error) {
	if !reContainer.MatchString(container) {
		return nil, refuse("bad container name")
	}
	out, errb, err := r.Run(ctx, "docker", "container", "inspect", "--format", "{{.Id}}", "--", container)
	if err != nil {
		return nil, fmt.Errorf("docker container inspect: %s", short(errb, 200))
	}
	id := strings.TrimSpace(string(out))
	if !reContainerID.MatchString(id) {
		return nil, errors.New("unexpected container id from docker")
	}
	out, errb, err = r.Run(ctx, "docker", "container", "ls", "--all", "--quiet", "--no-trunc")
	if err != nil {
		return nil, fmt.Errorf("docker container ls: %s", short(errb, 200))
	}
	ids := strings.Fields(string(out))
	if len(ids) == 0 {
		return nil, nil
	}
	for _, i := range ids {
		if !reContainerID.MatchString(i) {
			return nil, errors.New("unexpected container id from docker")
		}
	}
	args := append([]string{"container", "inspect", "--format", "{{.Name}} {{.HostConfig.NetworkMode}}", "--"}, ids...)
	out, errb, err = r.Run(ctx, "docker", args...)
	if err != nil {
		return nil, fmt.Errorf("docker container inspect: %s", short(errb, 200))
	}
	var names []string
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		name, mode, ok := strings.Cut(strings.TrimSpace(line), " ")
		name = strings.TrimPrefix(name, "/")
		if ok && mode == "container:"+id && reContainer.MatchString(name) {
			names = append(names, name)
		}
	}
	return names, nil
}

// --- OpenMediaVault ------------------------------------------------------------

// OMV deploys through OpenMediaVault's compose plugin: omv-rpc
// Compose.doServiceCommand for pull and up (run by OpenMediaVault as a
// background job, polled with Exec.getOutput), and omv-compose-run
// --dry-run for previews. Only containers whose compose file is an
// OpenMediaVault stack are accepted.
type OMV struct {
	Run  Runner
	Poll time.Duration // how often to read job output; default 1 s
}

func (o *OMV) Name() string { return "openmediavault" }

func (o *OMV) rpc(ctx context.Context, service, method string, params any) ([]byte, error) {
	b, err := json.Marshal(params)
	if err != nil {
		return nil, err
	}
	out, errb, err := o.Run.Run(ctx, "omv-rpc", "-u", "admin", service, method, string(b))
	if err != nil {
		msg := omvMessage(errb)
		if msg == "" {
			msg = omvMessage(out)
		}
		return nil, fmt.Errorf("%s.%s failed: %s", service, method, msg)
	}
	return out, nil
}

// omvMessage keeps the message of an OpenMediaVault RPC error and drops
// its PHP stack trace, which says nothing useful to the person updating.
func omvMessage(b []byte) string {
	s := strings.TrimSpace(string(b))
	if i := strings.Index(s, "{"); i >= 0 {
		var r struct {
			Error *struct {
				Message string `json:"message"`
			} `json:"error"`
		}
		if json.Unmarshal([]byte(s[i:]), &r) == nil && r.Error != nil && r.Error.Message != "" {
			return short([]byte(r.Error.Message), 2000)
		}
	}
	return short(b, 2000)
}

func (o *OMV) stacks(ctx context.Context) (map[string]bool, error) {
	out, err := o.rpc(ctx, "Compose", "getFileList", map[string]int{"start": 0, "limit": -1})
	if err != nil {
		return nil, err
	}
	var resp struct {
		Data []struct {
			Name string `json:"name"`
		} `json:"data"`
	}
	if err := json.Unmarshal(out, &resp); err != nil {
		return nil, errors.New("unexpected answer from Compose.getFileList")
	}
	names := map[string]bool{}
	for _, d := range resp.Data {
		names[d.Name] = true
	}
	return names, nil
}

func (o *OMV) Resolve(ctx context.Context, container string) (Target, error) {
	c, err := dockerInspect(ctx, o.Run, container)
	if err != nil {
		return Target{}, err
	}
	files := c.Config.Labels["com.docker.compose.project.config_files"]
	service := c.Config.Labels["com.docker.compose.service"]
	if files == "" || service == "" {
		return Target{}, unmanaged("%s was not started by docker compose, so OpenMediaVault can't update it", container)
	}
	path := strings.Split(files, ",")[0]
	stack := filepath.Base(filepath.Dir(path))
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || filepath.Base(path) != stack+".yml" ||
		!reStack.MatchString(stack) {
		return Target{}, unmanaged("%s is not managed by OpenMediaVault (compose file %s); update it manually", container, path)
	}
	if !reService.MatchString(service) {
		return Target{}, refuse("unexpected compose service name")
	}
	names, err := o.stacks(ctx)
	if err != nil {
		return Target{}, err
	}
	if !names[stack] {
		return Target{}, unmanaged("%s is not managed by OpenMediaVault (no stack named %q); update it manually", container, stack)
	}
	if !reImageID.MatchString(c.Image) || !reRef.MatchString(c.Config.Image) {
		return Target{}, errors.New("unexpected image details from docker inspect")
	}
	return Target{
		Container: container, Stack: stack, Path: path, Service: service,
		ImageRef: c.Config.Image, ImageID: c.Image,
	}, nil
}

// composeArgs are the only compose commands the executor ever sends.
func composeArgs(action string) ([]string, error) {
	switch action {
	case "pull":
		return []string{"pull"}, nil
	case "up":
		return []string{"up", "-d"}, nil
	case "recreate":
		return []string{"up", "-d", "--no-deps", "--force-recreate"}, nil
	}
	return nil, refuse("unknown action %q", action)
}

func (o *OMV) Preview(ctx context.Context, t Target, action string) (string, error) {
	args, err := composeArgs(action)
	if err != nil {
		return "", err
	}
	full := append([]string{"--dry-run", t.Stack}, append(args, t.Service)...)
	out, errb, err := o.Run.Run(ctx, "omv-compose-run", full...)
	if err != nil {
		return "", fmt.Errorf("omv-compose-run --dry-run: %s", short(errb, 500))
	}
	return strings.TrimSpace(string(out)), nil
}

func (o *OMV) service(ctx context.Context, t Target, action string) (string, error) {
	args, err := composeArgs(action)
	if err != nil {
		return "", err
	}
	// OpenMediaVault splits the command into words and escapes each one.
	command := strings.Join(args, " ")
	out, err := o.rpc(ctx, "Compose", "doServiceCommand", map[string]string{
		"path": t.Path, "service": t.Service, "command": command, "command2": "",
	})
	if err != nil {
		return "", err
	}
	var job string
	if err := json.Unmarshal(out, &job); err != nil || job == "" {
		return "", errors.New("unexpected answer from Compose.doServiceCommand")
	}
	return o.follow(ctx, job)
}

// follow reads a background job's output until it ends. OpenMediaVault
// raises the job's error from getOutput, so a failed compose run returns
// an error carrying its message.
func (o *OMV) follow(ctx context.Context, job string) (string, error) {
	every := o.Poll
	if every <= 0 {
		every = time.Second
	}
	var log strings.Builder
	pos := 0
	for {
		out, err := o.rpc(ctx, "Exec", "getOutput", map[string]any{"filename": job, "pos": pos})
		if err != nil {
			return log.String(), err
		}
		var r struct {
			Pos     int    `json:"pos"`
			Output  string `json:"output"`
			Running bool   `json:"running"`
		}
		if err := json.Unmarshal(out, &r); err != nil {
			return log.String(), errors.New("unexpected answer from Exec.getOutput")
		}
		if log.Len() < MaxOutput {
			log.WriteString(r.Output)
		}
		if r.Pos > pos {
			pos = r.Pos
		}
		if !r.Running {
			// getOutput raises the job's error itself (as an RPC error,
			// handled above), so reaching here means the job succeeded.
			// OpenMediaVault may already have removed the job's status
			// file once it reported the end; isRunning is only a tidy-up
			// for versions that don't, and its answer is ignored.
			_, _ = o.rpc(ctx, "Exec", "isRunning", map[string]string{"filename": job})
			return log.String(), nil
		}
		select {
		case <-ctx.Done():
			return log.String(), ctx.Err()
		case <-time.After(every):
		}
	}
}

func (o *OMV) Pull(ctx context.Context, t Target) (string, error) { return o.service(ctx, t, "pull") }
func (o *OMV) Up(ctx context.Context, t Target) (string, error)   { return o.service(ctx, t, "up") }
func (o *OMV) Recreate(ctx context.Context, t Target) (string, error) {
	return o.service(ctx, t, "recreate")
}
func (o *OMV) Followers(ctx context.Context, container string) ([]string, error) {
	return dockerFollowers(ctx, o.Run, container)
}

func (o *OMV) ImageID(ctx context.Context, ref string) (string, error) {
	return dockerImageID(ctx, o.Run, ref)
}

func (o *OMV) HasImage(ctx context.Context, id string) (bool, error) {
	return dockerHasImage(ctx, o.Run, id)
}

func (o *OMV) Tag(ctx context.Context, id, ref string) error { return dockerTag(ctx, o.Run, id, ref) }
func (o *OMV) Untag(ctx context.Context, ref string) error   { return dockerUntag(ctx, o.Run, ref) }

func (o *OMV) Health(ctx context.Context, container string) (string, string, error) {
	return dockerHealth(ctx, o.Run, container)
}

func (o *OMV) Control(ctx context.Context, t Target, verb string) (string, error) {
	return dockerControl(ctx, o.Run, verb, t.Container)
}
