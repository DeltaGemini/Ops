// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"time"
)

func withPoint(t *testing.T, ex *Executor, age time.Duration) RollbackPoint {
	t.Helper()
	rp := RollbackPoint{ImageRef: "example/app:latest", ImageID: idOld, Tag: RollbackTag("app"),
		SavedAt: float64(now.Add(-age).Unix())}
	if err := ex.State.SetRollback("app", rp); err != nil {
		t.Fatal(err)
	}
	return rp
}

func TestExpireRollbacks(t *testing.T) {
	ctx := context.Background()
	week := 7 * 24 * time.Hour
	cases := []struct {
		name     string
		age      time.Duration
		keep     time.Duration
		health   string
		image    string
		untagErr error
		released bool
	}{
		{name: "old, healthy, newer image", age: week + time.Hour, keep: week, image: idNew, released: true},
		{name: "no health check", age: week + time.Hour, keep: week, health: "running/", image: idNew, released: true},
		{name: "too young", age: week - time.Hour, keep: week, image: idNew},
		{name: "keeping turned off", age: 400 * 24 * time.Hour, keep: 0, image: idNew},
		{name: "unhealthy", age: week + time.Hour, keep: week, health: "running/unhealthy", image: idNew},
		{name: "still starting", age: week + time.Hour, keep: week, health: "running/starting", image: idNew},
		{name: "stopped", age: week + time.Hour, keep: week, health: "exited/", image: idNew},
		{name: "rolled back to the kept image", age: week + time.Hour, keep: week, image: idOld},
		{name: "docker refuses", age: week + time.Hour, keep: week, image: idNew, untagErr: errors.New("conflict")},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			ex, fb, auditPath := setup(t)
			ex.RollbackKeep = c.keep
			fb.target.ImageID = c.image
			fb.health = c.health
			if c.untagErr != nil {
				fb.untagFn = func(string) error { return c.untagErr }
			}
			rp := withPoint(t, ex, c.age)
			got := ex.ExpireRollbacks(ctx)
			_, kept := ex.State.GetRollback("app")
			if c.released {
				if len(got) != 1 || got[0] != "app" || kept || len(fb.untag) != 1 || fb.untag[0] != rp.Tag {
					t.Fatalf("want released: got %v, kept %v, untag %v", got, kept, fb.untag)
				}
				b, _ := os.ReadFile(auditPath)
				if !strings.Contains(string(b), `"command":"expire_rollback"`) || !strings.Contains(string(b), `"status":"done"`) {
					t.Fatalf("audit log: %s", b)
				}
				return
			}
			if len(got) != 0 || !kept || len(fb.untag) != 0 {
				t.Fatalf("want kept: got %v, kept %v, untag %v", got, kept, fb.untag)
			}
		})
	}
}

func TestRollbackRefusalSaysCopiesExpire(t *testing.T) {
	hub := newHub(t, "hub-a")
	ex, _, _ := setup(t, hub)
	ex.RollbackKeep = 7 * 24 * time.Hour
	res := ex.Handle(context.Background(), seal(hub, payload(hub, CmdRollback, "app")))
	if !strings.Contains(res.Error, "released 7 days after") {
		t.Fatalf("refusal: %+v", res)
	}
}

func TestDockerUntagOnlyRollbackTags(t *testing.T) {
	var errb string
	var rerr error
	r := &fakeRunner{answers: func([]string) (string, string, error) { return "", errb, rerr }}
	ctx := context.Background()
	for _, bad := range []string{"example/app:latest", "ops-rollback/app:latest", "ops-rollback/../x:previous", "sha256:" + strings.Repeat("a", 64)} {
		if err := dockerUntag(ctx, r, bad); err == nil {
			t.Fatalf("%s: untag allowed", bad)
		}
	}
	if len(r.calls) != 0 {
		t.Fatalf("ran %v", r.calls)
	}
	if err := dockerUntag(ctx, r, RollbackTag("Media_Server")); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(r.calls[0], " "); got != "docker image rm -- ops-rollback/media_server:previous" {
		t.Fatalf("ran %q", got)
	}
	errb, rerr = "Error response from daemon: No such image: ops-rollback/x:previous", errors.New("exit 1")
	if err := dockerUntag(ctx, r, RollbackTag("x")); err != nil {
		t.Fatalf("missing tag should count as removed: %v", err)
	}
}
