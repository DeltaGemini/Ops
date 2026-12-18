// SPDX-License-Identifier: AGPL-3.0-or-later

package ondemand

import (
	"context"
	"encoding/binary"
	"errors"
	"strings"
	"testing"
	"time"

	"ops/agent/internal/docker"
)

type fakeDocker struct {
	images      []docker.Image
	imagesErr   error
	imageCalls  int
	logs        []byte
	multiplexed bool
	logsErr     error
	tail        int
	block       chan struct{}
	entered     chan struct{}
}

func (f *fakeDocker) Images(context.Context) ([]docker.Image, error) {
	f.imageCalls++
	return f.images, f.imagesErr
}

func (f *fakeDocker) Logs(_ context.Context, _ string, tail, _ int) ([]byte, bool, error) {
	if f.block != nil {
		f.entered <- struct{}{}
		<-f.block
		return f.logs, f.multiplexed, f.logsErr
	}
	f.tail = tail
	return f.logs, f.multiplexed, f.logsErr
}

func frame(stream byte, s string) []byte {
	h := make([]byte, 8)
	h[0] = stream
	binary.BigEndian.PutUint32(h[4:], uint32(len(s)))
	return append(h, s...)
}

func TestDemuxSplitsStreamsAndTimestamps(t *testing.T) {
	var body []byte
	body = append(body, frame(1, "2026-12-18T10:00:00.000000001Z started\n")...)
	body = append(body, frame(2, "2026-12-18T10:00:01.5Z \x1b[31mwarning\x1b[0m: disk\n")...)
	body = append(body, frame(1, "2026-12-18T10:00:02Z no newline")...)
	got := demux(body)
	if len(got) != 3 {
		t.Fatalf("got %d lines: %+v", len(got), got)
	}
	if got[0] != (Line{Stream: "stdout", Time: "2026-12-18T10:00:00.000000001Z", Text: "started"}) {
		t.Errorf("first line %+v", got[0])
	}
	if got[1].Stream != "stderr" || got[1].Text != "warning: disk" {
		t.Errorf("colour codes should go: %+v", got[1])
	}
	if got[2].Text != "no newline" {
		t.Errorf("last line %+v", got[2])
	}
}

func TestDemuxSurvivesACutOffFrame(t *testing.T) {
	body := frame(1, "2026-12-18T10:00:00Z complete\n")
	cut := frame(2, "2026-12-18T10:00:01Z this frame was cut off by the read limit\n")
	body = append(body, cut[:20]...)
	got := demux(body)
	if len(got) != 2 || got[0].Text != "complete" || got[1].Stream != "stderr" {
		t.Fatalf("got %+v", got)
	}
}

func TestCleanDropsControlCharacters(t *testing.T) {
	if got := clean("a\tb\x00c\x07d\x1b]0;title\x07e"); got != "a\tbcde" {
		t.Errorf("got %q", got)
	}
	if got := clean(string([]byte{'o', 'k', 0xff})); got != "ok\uFFFD" {
		t.Errorf("invalid UTF-8: %q", got)
	}
	long := clean(strings.Repeat("é", maxLineLen))
	if len(long) > maxLineLen+len("…") || !strings.HasSuffix(long, "…") {
		t.Errorf("long line not cut cleanly: %d bytes", len(long))
	}
}

func TestTailIsOffUnlessTheOwnerTurnsItOn(t *testing.T) {
	f := &fakeDocker{logs: []byte("hello\n")}
	r := &Reader{Docker: f}
	got := r.Tail(context.Background(), "abc", 10)
	if !strings.Contains(got.Error, "OPS_CONTAINER_LOGS=on") || len(got.Lines) != 0 || f.tail != 0 {
		t.Fatalf("logs read while off: %+v", got)
	}
}

func TestTailClampsLinesAndExplainsTheProxy(t *testing.T) {
	f := &fakeDocker{logs: []byte("one\ntwo\nthree\n")}
	r := &Reader{Docker: f, LogsOn: true}
	got := r.Tail(context.Background(), "abc", 2)
	if len(got.Lines) != 2 || got.Lines[0].Text != "two" || got.Lines[1].Stream != "" {
		t.Fatalf("got %+v", got)
	}
	r.Tail(context.Background(), "abc", 50000)
	if f.tail != MaxLines {
		t.Errorf("asked Docker for %d lines", f.tail)
	}
	r.Tail(context.Background(), "abc", 0)
	if f.tail != DefaultLines {
		t.Errorf("default: asked Docker for %d lines", f.tail)
	}
	f.logsErr = docker.ErrForbidden{Path: "/containers/{id}/logs"}
	if got := r.Tail(context.Background(), "abc", 5); !strings.Contains(got.Error, "CONTAINERS=1") {
		t.Errorf("proxy refusal: %+v", got)
	}
}

func TestTailRunsAtMostTwoAtATime(t *testing.T) {
	f := &fakeDocker{logs: []byte("x\n"), block: make(chan struct{}), entered: make(chan struct{}, 2)}
	r := &Reader{Docker: f, LogsOn: true}
	done := make(chan Logs, 2)
	for range 2 {
		go func() { done <- r.Tail(context.Background(), "abc", 5) }()
	}
	<-f.entered
	<-f.entered
	if got := r.Tail(context.Background(), "abc", 5); !strings.Contains(got.Error, "already reading") {
		t.Fatalf("third read: %+v", got)
	}
	close(f.block)
	for range 2 {
		if got := <-done; got.Error != "" {
			t.Errorf("blocked read: %+v", got)
		}
	}
}

func TestLimitKeepsTheNewestLinesThatFit(t *testing.T) {
	var lines []Line
	for range 400 {
		lines = append(lines, Line{Text: strings.Repeat("x", 1000)})
	}
	lines[len(lines)-1].Text = "newest"
	got := limit(lines, 1000)
	if !got.Truncated || got.Lines[len(got.Lines)-1].Text != "newest" || len(got.Lines) >= 400 {
		t.Fatalf("kept %d lines, truncated %v", len(got.Lines), got.Truncated)
	}
}

func TestImagesAreSharedForAMinute(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	f := &fakeDocker{images: []docker.Image{
		{ID: "sha256:bbb", RepoTags: []string{"<none>:<none>"}, Size: 10, SharedSize: -1},
		{ID: "sha256:aaa", RepoTags: []string{"nginx:1.27", "nginx:latest"}, Size: 200, SharedSize: 50},
	}}
	r := &Reader{Docker: f, Now: func() time.Time { return now }}
	got := r.Images(context.Background())
	if len(got.Images) != 2 || got.Images[0].ID != "sha256:aaa" || len(got.Images[1].Tags) != 0 {
		t.Fatalf("got %+v", got)
	}
	if got.Images[0].SharedSize != 50 || got.Images[0].Tags[1] != "nginx:latest" {
		t.Errorf("first image %+v", got.Images[0])
	}
	r.Images(context.Background())
	now = now.Add(2 * time.Minute)
	r.Images(context.Background())
	if f.imageCalls != 2 {
		t.Errorf("read the image list %d times", f.imageCalls)
	}
}

func TestImagesExplainAProxyRefusal(t *testing.T) {
	r := &Reader{Docker: &fakeDocker{imagesErr: docker.ErrForbidden{Path: "/images/json"}}}
	if got := r.Images(context.Background()); !strings.Contains(got.Error, "IMAGES=1") {
		t.Fatalf("got %+v", got)
	}
	r = &Reader{Docker: &fakeDocker{imagesErr: errors.New("boom")}}
	if got := r.Images(context.Background()); got.Error != "boom" || got.Images == nil {
		t.Fatalf("got %+v", got)
	}
}
