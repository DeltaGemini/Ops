// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type fakeFile struct{ dir bool }

func (f fakeFile) Name() string { return "f" }
func (f fakeFile) Size() int64  { return 1 }
func (f fakeFile) Mode() fs.FileMode {
	m := fs.FileMode(0o644)
	if f.dir {
		m |= fs.ModeDir
	}
	return m
}
func (f fakeFile) ModTime() time.Time { return time.Time{} }
func (f fakeFile) IsDir() bool        { return f.dir }
func (f fakeFile) Sys() any           { return nil }

func composeInspect(labels map[string]string) string {
	b, _ := json.Marshal([]map[string]any{{
		"Name": "/app", "Image": idOld,
		"Config": map[string]any{"Image": "example/app:1.2", "Labels": labels},
	}})
	return string(b)
}

func composeLabels() map[string]string {
	return map[string]string{
		"com.docker.compose.project":              "media",
		"com.docker.compose.service":              "app",
		"com.docker.compose.project.config_files": "/srv/stacks/media/compose.yaml,/srv/stacks/media/compose.override.yaml",
		"com.docker.compose.project.working_dir":  "/srv/stacks/media",
	}
}

func newCompose(labels map[string]string, upFails bool) (*Compose, *fakeRunner) {
	r := &fakeRunner{answers: func(a []string) (string, string, error) {
		switch {
		case a[0] == "docker" && a[1] == "container":
			return composeInspect(labels), "", nil
		case a[0] == "docker" && a[1] == "compose":
			joined := strings.Join(a, " ")
			if strings.Contains(joined, " up ") && upFails {
				return "", "service app: port already allocated", errors.New("exit status 1")
			}
			if strings.Contains(joined, "--dry-run") {
				return "", "DRY-RUN MODE - Container media-app-1 Recreate", nil
			}
			return "", "Container media-app-1 Started", nil
		}
		return "", "unexpected", fmt.Errorf("unexpected %v", a)
	}}
	c := &Compose{Run: r, Roots: []string{"/srv/stacks"}, Stat: func(p string) (os.FileInfo, error) {
		if strings.HasPrefix(p, "/srv/stacks/media/") {
			return fakeFile{}, nil
		}
		return nil, fs.ErrNotExist
	}}
	return c, r
}

func TestComposeBackend(t *testing.T) {
	ctx := context.Background()
	c, r := newCompose(composeLabels(), false)
	tg, err := c.Resolve(ctx, "app")
	if err != nil {
		t.Fatal(err)
	}
	if tg.Stack != "media" || tg.Service != "app" || tg.Dir != "/srv/stacks/media" || len(tg.Files) != 2 || tg.ImageRef != "example/app:1.2" {
		t.Fatalf("%+v", tg)
	}
	prev, err := c.Preview(ctx, tg, "up")
	if err != nil {
		t.Fatal(err)
	}
	want := "docker compose --project-name media --project-directory /srv/stacks/media --file /srv/stacks/media/compose.yaml --file /srv/stacks/media/compose.override.yaml up -d -- app"
	if !strings.HasPrefix(prev, want) || !strings.Contains(prev, "DRY-RUN") {
		t.Fatalf("preview %q", prev)
	}
	if _, err := c.Pull(ctx, tg); err != nil {
		t.Fatal(err)
	}
	last := strings.Join(r.calls[len(r.calls)-1], " ")
	if !strings.HasSuffix(last, "pull -- app") || strings.Contains(last, "--dry-run") {
		t.Fatalf("pull ran %q", last)
	}
	out, err := c.Up(ctx, tg)
	if err != nil || !strings.Contains(out, "Started") {
		t.Fatalf("up: %q %v", out, err)
	}
	for _, call := range r.calls {
		for _, a := range call {
			if a == "sh" || a == "-c" || strings.Contains(a, ";") {
				t.Fatalf("shell-like argument in %v", call)
			}
		}
	}

	c2, _ := newCompose(composeLabels(), true)
	tg2, _ := c2.Resolve(ctx, "app")
	if _, err := c2.Up(ctx, tg2); err == nil || !strings.Contains(err.Error(), "port already allocated") {
		t.Fatalf("failed up: %v", err)
	}
}

func TestComposeRefuses(t *testing.T) {
	ctx := context.Background()
	cases := map[string]func(map[string]string){
		"not compose":   func(l map[string]string) { delete(l, "com.docker.compose.project") },
		"outside roots": func(l map[string]string) { l["com.docker.compose.project.working_dir"] = "/home/someone/media" },
		"file outside":  func(l map[string]string) { l["com.docker.compose.project.config_files"] = "/etc/compose.yaml" },
		"relative file": func(l map[string]string) { l["com.docker.compose.project.config_files"] = "media/compose.yaml" },
		"dot-dot":       func(l map[string]string) { l["com.docker.compose.project.config_files"] = "/srv/stacks/../etc/x.yaml" },
		"missing file": func(l map[string]string) {
			l["com.docker.compose.project.config_files"] = "/srv/stacks/other/compose.yaml"
		},
		"bad project name": func(l map[string]string) { l["com.docker.compose.project"] = "Media; rm" },
		"env outside":      func(l map[string]string) { l["com.docker.compose.project.environment_file"] = "/root/.env" },
		"similar prefix":   func(l map[string]string) { l["com.docker.compose.project.working_dir"] = "/srv/stacks-evil/media" },
	}
	for name, change := range cases {
		l := composeLabels()
		change(l)
		c, _ := newCompose(l, false)
		_, err := c.Resolve(ctx, "app")
		var ref *Refusal
		if err == nil || !errors.As(err, &ref) {
			t.Errorf("%s: want refusal, got %v", name, err)
		}
	}
}

func TestComposeEnvFile(t *testing.T) {
	l := composeLabels()
	l["com.docker.compose.project.environment_file"] = "/srv/stacks/media/.env"
	c, _ := newCompose(l, false)
	tg, err := c.Resolve(context.Background(), "app")
	if err != nil {
		t.Fatal(err)
	}
	a, _ := c.args(tg, "pull", false)
	if !strings.Contains(strings.Join(a, " "), "--env-file /srv/stacks/media/.env pull -- app") {
		t.Fatalf("%v", a)
	}
}

func TestLoadConfigCompose(t *testing.T) {
	dir := t.TempDir()
	hub := newHub(t, "hub-a")
	key := base64.StdEncoding.EncodeToString(hub.pub)
	p := filepath.Join(dir, "c.json")
	os.WriteFile(p, []byte(fmt.Sprintf(`{"node":"node-a","backend":"compose","compose_roots":["/srv/stacks"],"hub_keys":{"hub-a":%q}}`, key)), 0o644)
	c, _, err := LoadConfig(p)
	if err != nil || c.Backend != "compose" {
		t.Fatalf("%+v %v", c, err)
	}
	if b := NewBackend(c, ExecRunner{}); b.Name() != "compose" {
		t.Fatalf("backend %s", b.Name())
	}
	for _, bad := range []string{
		`{"node":"node-a","backend":"compose","hub_keys":{"hub-a":%q}}`,
		`{"node":"node-a","backend":"compose","compose_roots":["/"],"hub_keys":{"hub-a":%q}}`,
		`{"node":"node-a","backend":"compose","compose_roots":["srv"],"hub_keys":{"hub-a":%q}}`,
		`{"node":"node-a","backend":"omv","compose_roots":["/srv"],"hub_keys":{"hub-a":%q}}`,
	} {
		os.WriteFile(p, []byte(fmt.Sprintf(bad, key)), 0o644)
		if _, _, err := LoadConfig(p); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}
