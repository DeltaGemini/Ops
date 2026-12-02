// SPDX-License-Identifier: AGPL-3.0-or-later

package snapshot

import (
	"context"
	"errors"
	"testing"
	"time"

	"ops/agent/internal/docker"
)

type fakeDocker struct {
	containers []docker.Container
	err        error
}

func (f *fakeDocker) Version(context.Context) (docker.Version, error) {
	return docker.Version{Version: "29.0.0"}, f.err
}

func (f *fakeDocker) Containers(context.Context) ([]docker.Container, error) {
	return f.containers, nil
}

func TestCollect(t *testing.T) {
	d := &fakeDocker{containers: []docker.Container{
		{ID: "bbbbbbbbbbbbbbbbbbbb", Names: []string{"/sonarr"}, Image: "lscr.io/linuxserver/sonarr", State: "exited"},
		{
			ID: "aaaaaaaaaaaaaaaaaaaa", Names: []string{"/jellyfin"}, Image: "jellyfin/jellyfin", State: "running",
			Ports: []docker.Port{
				{IP: "::", PrivatePort: 8096, PublicPort: 8096, Type: "tcp"},
				{IP: "0.0.0.0", PrivatePort: 8096, PublicPort: 8096, Type: "tcp"},
				{PrivatePort: 7359, Type: "udp"},
			},
			Labels: map[string]string{
				"com.docker.compose.project": "media",
				"ops.group":                  "Media",
				"some.app.password":          "hunter2",
			},
		},
	}}
	c := &Collector{Docker: d, HostRoot: t.TempDir(), ProcRoot: t.TempDir(), Now: func() time.Time { return time.Unix(100, 0) }}
	s := c.Collect(context.Background())
	if !s.Docker.Available || s.Docker.Version != "29.0.0" || s.CollectedAt != 100 {
		t.Fatalf("docker: %+v", s.Docker)
	}
	if len(s.Containers) != 2 || s.Containers[0].Name != "jellyfin" || s.Containers[0].ID != "aaaaaaaaaaaa" {
		t.Fatalf("containers: %+v", s.Containers)
	}
	j := s.Containers[0]
	if len(j.Ports) != 2 || j.Ports[0].Private != 7359 || j.Ports[1].Public != 8096 {
		t.Fatalf("ports: %+v", j.Ports)
	}
	if _, leaked := j.Labels["some.app.password"]; leaked || j.Labels["ops.group"] != "Media" || len(j.Labels) != 2 {
		t.Fatalf("labels: %+v", j.Labels)
	}
}

func TestDockerError(t *testing.T) {
	c := &Collector{Docker: &fakeDocker{err: errors.New("connection refused")}, HostRoot: t.TempDir()}
	s := c.Collect(context.Background())
	if s.Docker.Available || s.Docker.Error != "connection refused" || s.Containers == nil {
		t.Fatalf("got %+v", s)
	}
}

func TestNoDocker(t *testing.T) {
	s := (&Collector{HostRoot: t.TempDir()}).Collect(context.Background())
	if s.Docker.Available || s.Docker.Error != "" || len(s.Containers) != 0 {
		t.Fatalf("got %+v", s)
	}
}

func TestFingerprintIgnoresTimeAndUptime(t *testing.T) {
	a := Snapshot{Type: "snapshot", CollectedAt: 1}
	a.Host.Uptime = 10
	b := a
	b.CollectedAt, b.Host.Uptime = 2, 20
	if Fingerprint(a) != Fingerprint(b) {
		t.Fatal("timestamps changed the fingerprint")
	}
	b.Containers = []Container{{Name: "x"}}
	if Fingerprint(a) == Fingerprint(b) {
		t.Fatal("container change did not change the fingerprint")
	}
}
