// SPDX-License-Identifier: AGPL-3.0-or-later

package docker

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

func fakeEngine(t *testing.T) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			t.Errorf("client sent %s; only GET is allowed", r.Method)
			w.WriteHeader(http.StatusForbidden)
			return
		}
		switch r.URL.Path {
		case "/version":
			w.Write([]byte(`{"Version":"29.0.0","ApiVersion":"1.52"}`))
		case "/containers/json":
			if r.URL.Query().Get("all") != "1" {
				t.Errorf("expected all=1")
			}
			w.Write([]byte(`[{"Id":"abc","Names":["/jellyfin"],"Image":"jellyfin/jellyfin","State":"running",
				"Status":"Up 1 hour","Created":1700000000,
				"Ports":[{"IP":"0.0.0.0","PrivatePort":8096,"PublicPort":8096,"Type":"tcp"}],
				"Labels":{"com.docker.compose.project":"media"}}]`))
		default:
			http.NotFound(w, r)
		}
	})
}

func TestTCP(t *testing.T) {
	srv := httptest.NewServer(fakeEngine(t))
	defer srv.Close()
	c, err := New("tcp://" + strings.TrimPrefix(srv.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	v, err := c.Version(context.Background())
	if err != nil || v.Version != "29.0.0" {
		t.Fatalf("version: %v %+v", err, v)
	}
	cs, err := c.Containers(context.Background())
	if err != nil || len(cs) != 1 || cs[0].Names[0] != "/jellyfin" || cs[0].Ports[0].PublicPort != 8096 {
		t.Fatalf("containers: %v %+v", err, cs)
	}
}

func TestUnixSocket(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "d.sock")
	l, err := net.Listen("unix", sock)
	if err != nil {
		t.Skip("unix sockets unavailable:", err)
	}
	srv := &httptest.Server{Listener: l, Config: &http.Server{Handler: fakeEngine(t)}}
	srv.Start()
	defer srv.Close()
	c, err := New("unix://" + sock)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.Version(context.Background()); err != nil {
		t.Fatal(err)
	}
}

func TestErrorStatus(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "forbidden by proxy", http.StatusForbidden)
	}))
	defer srv.Close()
	c, _ := New(srv.URL)
	if _, err := c.Containers(context.Background()); err == nil || !strings.Contains(err.Error(), "403") {
		t.Fatalf("expected a 403 error, got %v", err)
	}
}

func TestBadHost(t *testing.T) {
	for _, h := range []string{"ftp://x", "tcp://", "::bad"} {
		if _, err := New(h); err == nil {
			t.Errorf("%q: expected error", h)
		}
	}
}

func TestInspectNeverDecodesTheEnvironment(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/containers/abc/json" {
			t.Errorf("unexpected %s %s", r.Method, r.URL.Path)
		}
		_, _ = w.Write([]byte(`{"Config":{"User":"0","Env":["DB_PASSWORD=hunter2"]},
			"HostConfig":{"Privileged":true,"NetworkMode":"host"},"Mounts":[{"Type":"bind","Source":"/a","Destination":"/b","RW":true}]}`))
	}))
	defer srv.Close()
	c, err := New("tcp://" + strings.TrimPrefix(srv.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	in, err := c.InspectContainer(context.Background(), "abc")
	if err != nil {
		t.Fatal(err)
	}
	if !in.HostConfig.Privileged || in.HostConfig.NetworkMode != "host" || in.Config.User != "0" || len(in.Mounts) != 1 {
		t.Fatalf("inspect = %+v", in)
	}
	if b, _ := json.Marshal(in); strings.Contains(string(b), "hunter2") {
		t.Fatal("the environment was decoded")
	}
}

func TestImagesAsksForSharedSize(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/images/json" || r.URL.Query().Get("shared-size") != "1" {
			t.Errorf("unexpected %s %s", r.Method, r.URL)
		}
		w.Write([]byte(`[{"Id":"sha256:aaa","RepoTags":["nginx:1.27"],"Created":1700000000,"Size":1000,"SharedSize":400,"Labels":{"secret":"x"}}]`))
	}))
	defer srv.Close()
	c, _ := New(srv.URL)
	got, err := c.Images(context.Background())
	if err != nil || len(got) != 1 || got[0].SharedSize != 400 || got[0].RepoTags[0] != "nginx:1.27" {
		t.Fatalf("got %+v, %v", got, err)
	}
}

func TestProxyRefusalIsForbidden(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "forbidden by proxy", http.StatusForbidden)
	}))
	defer srv.Close()
	c, _ := New(srv.URL)
	var forbidden ErrForbidden
	if _, err := c.Images(context.Background()); !errors.As(err, &forbidden) || forbidden.Path != "/images/json" {
		t.Fatalf("images: %v", err)
	}
	if _, _, err := c.Logs(context.Background(), "abc", 10, 1024); !errors.As(err, &forbidden) {
		t.Fatalf("logs: %v", err)
	}
}

func TestLogsReadsTheTailWithoutFollowing(t *testing.T) {
	var contentType string
	body := "\x01\x00\x00\x00\x00\x00\x00\x03hi\n"
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if r.Method != http.MethodGet || r.URL.Path != "/containers/abc/logs" || q.Get("tail") != "50" ||
			q.Get("timestamps") != "1" || q.Get("follow") != "" || q.Get("stdout") != "1" || q.Get("stderr") != "1" {
			t.Errorf("unexpected %s %s", r.Method, r.URL)
		}
		if contentType != "" {
			w.Header().Set("Content-Type", contentType)
		}
		w.Write([]byte(body))
	}))
	defer srv.Close()
	c, _ := New(srv.URL)
	for _, tc := range []struct {
		ct, body string
		mux      bool
	}{
		{"application/vnd.docker.multiplexed-stream", body, true},
		{"application/vnd.docker.raw-stream", body, false},
		{"application/octet-stream", body, true},
		{"application/octet-stream", "plain tty output\n", false},
	} {
		contentType, body = tc.ct, tc.body
		got, mux, err := c.Logs(context.Background(), "abc", 50, 1<<20)
		if err != nil || mux != tc.mux || string(got) != tc.body {
			t.Errorf("%s: got %q, %v, %v", tc.ct, got, mux, err)
		}
	}
	body = strings.Repeat("x", 100)
	got, _, _ := c.Logs(context.Background(), "abc", 50, 10)
	if len(got) != 10 {
		t.Errorf("read %d bytes past the limit", len(got))
	}
}
