// SPDX-License-Identifier: AGPL-3.0-or-later

// Package ondemand answers a hub's read-only questions that the agent
// doesn't report on its own: the node's image list (for the image cleanup
// report) and the tail of one container's log.
//
// Both are read only when a hub asks, with GET requests through the socket
// proxy, and are sent back over the existing connection. Nothing is kept:
// log lines in particular are never stored or written to the agent's own
// log.
package ondemand

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"ops/agent/internal/docker"
)

// Limits on what a hub may ask for and what is sent back.
const (
	DefaultLines  = 200
	MaxLines      = 1000
	maxLogBytes   = 2 << 20   // read from Docker at most
	maxReplyBytes = 256 << 10 // log text sent back at most
	maxLineLen    = 2000
	maxImages     = 2000
	maxTags       = 20
	imagesShare   = time.Minute // one image list read serves every hub for this long
	logTimeout    = 15 * time.Second
)

// API is the part of the Docker client these reads need.
type API interface {
	Images(ctx context.Context) ([]docker.Image, error)
	Logs(ctx context.Context, id string, tail, limit int) ([]byte, bool, error)
}

// Image is one image in the cleanup report.
type Image struct {
	ID         string   `json:"id"`
	Tags       []string `json:"tags"`
	Created    int64    `json:"created"`
	Size       int64    `json:"size"`
	SharedSize int64    `json:"shared_size"`
}

// Images is the answer to an image list request.
type Images struct {
	ReadAt float64 `json:"read_at"`
	Images []Image `json:"images"`
	Error  string  `json:"error,omitempty"`
}

// Line is one log line.
type Line struct {
	Stream string `json:"stream"` // "stdout", "stderr", or "" for a TTY
	Time   string `json:"time,omitempty"`
	Text   string `json:"text"`
}

// Logs is the answer to a log request.
type Logs struct {
	Lines     []Line `json:"lines"`
	Truncated bool   `json:"truncated,omitempty"`
	Error     string `json:"error,omitempty"`
}

// Reader answers the requests. Image lists are shared between hubs for a
// minute; at most two log reads run at a time.
type Reader struct {
	Docker API // nil when Docker collection is off
	// LogsOn is the node owner's choice (OPS_CONTAINER_LOGS); off by default.
	LogsOn bool
	Now    func() time.Time

	mu       sync.Mutex
	images   *Images
	imagesAt time.Time
	logSlots chan struct{}
	once     sync.Once
}

func (r *Reader) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// ProxyHint explains a refusal by the socket proxy.
const (
	imagesHint = "the socket proxy doesn't allow reading images; set IMAGES=1 on it (GET only)"
	logsHint   = "the socket proxy doesn't allow reading container logs; set CONTAINERS=1 on it (GET only)"
	logsOff    = "reading container logs is off on this node; its owner can turn it on with OPS_CONTAINER_LOGS=on"
)

// Images reads the image list, or returns the one read in the last minute.
func (r *Reader) Images(ctx context.Context) Images {
	if r.Docker == nil {
		return Images{ReadAt: unix(r.now()), Images: []Image{}, Error: "Docker collection is off on this node"}
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.images != nil && r.now().Sub(r.imagesAt) < imagesShare {
		return *r.images
	}
	out := Images{ReadAt: unix(r.now()), Images: []Image{}}
	list, err := r.Docker.Images(ctx)
	if err != nil {
		var forbidden docker.ErrForbidden
		if errors.As(err, &forbidden) {
			out.Error = imagesHint
		} else {
			out.Error = truncate(err.Error(), 250)
		}
	}
	for _, im := range list {
		if len(out.Images) == maxImages {
			break
		}
		tags := []string{}
		for _, t := range im.RepoTags {
			if t != "" && t != "<none>:<none>" && len(tags) < maxTags {
				tags = append(tags, truncate(t, 250))
			}
		}
		sort.Strings(tags)
		out.Images = append(out.Images, Image{
			ID: truncate(im.ID, 80), Tags: tags, Created: im.Created,
			Size: max(im.Size, 0), SharedSize: im.SharedSize,
		})
	}
	sort.Slice(out.Images, func(i, j int) bool { return out.Images[i].ID < out.Images[j].ID })
	r.images, r.imagesAt = &out, r.now()
	return out
}

// Tail reads the last lines of one container's log. id must be a
// container the agent reports (the caller checks).
func (r *Reader) Tail(ctx context.Context, id string, lines int) Logs {
	if !r.LogsOn {
		return Logs{Lines: []Line{}, Error: logsOff}
	}
	if r.Docker == nil {
		return Logs{Lines: []Line{}, Error: "Docker collection is off on this node"}
	}
	r.once.Do(func() { r.logSlots = make(chan struct{}, 2) })
	select {
	case r.logSlots <- struct{}{}:
		defer func() { <-r.logSlots }()
	default:
		return Logs{Lines: []Line{}, Error: "the agent is already reading two logs; try again in a moment"}
	}
	if lines <= 0 {
		lines = DefaultLines
	}
	lines = min(lines, MaxLines)
	ctx, cancel := context.WithTimeout(ctx, logTimeout)
	defer cancel()
	body, multiplexed, err := r.Docker.Logs(ctx, id, lines, maxLogBytes)
	if err != nil {
		var forbidden docker.ErrForbidden
		if errors.As(err, &forbidden) {
			return Logs{Lines: []Line{}, Error: logsHint}
		}
		return Logs{Lines: []Line{}, Error: truncate(err.Error(), 250)}
	}
	var out []Line
	if multiplexed {
		out = demux(body)
	} else {
		out = split("", body)
	}
	return limit(out, lines)
}

// demux splits Docker's multiplexed log stream: each frame is one byte
// for the stream (1 stdout, 2 stderr), three zero bytes, a big-endian
// length and that many bytes of output.
func demux(b []byte) []Line {
	streams := map[byte]string{0: "stdout", 1: "stdout", 2: "stderr"}
	var out []Line
	pending := map[string]*bytes.Buffer{}
	order := []string{}
	for len(b) >= 8 {
		stream, ok := streams[b[0]]
		if !ok {
			break
		}
		n := int(binary.BigEndian.Uint32(b[4:8]))
		b = b[8:]
		if n > len(b) {
			n = len(b) // cut off by the read limit
		}
		buf := pending[stream]
		if buf == nil {
			buf = &bytes.Buffer{}
			pending[stream] = buf
			order = append(order, stream)
		}
		buf.Write(b[:n])
		b = b[n:]
		// Emit complete lines as they arrive, keeping the order of frames.
		data := buf.Bytes()
		if i := bytes.LastIndexByte(data, '\n'); i >= 0 {
			out = append(out, split(stream, data[:i+1])...)
			rest := append([]byte(nil), data[i+1:]...)
			buf.Reset()
			buf.Write(rest)
		}
	}
	for _, s := range order {
		if pending[s].Len() > 0 {
			out = append(out, split(s, pending[s].Bytes())...)
		}
	}
	return out
}

// split cuts output into lines and takes the timestamp Docker puts in
// front of each one.
func split(stream string, b []byte) []Line {
	var out []Line
	for _, raw := range strings.Split(strings.TrimRight(string(b), "\n"), "\n") {
		raw = strings.TrimSuffix(raw, "\r")
		ts, text := "", raw
		if i := strings.IndexByte(raw, ' '); i > 0 && looksLikeTime(raw[:i]) {
			ts, text = raw[:i], raw[i+1:]
		}
		if ts == "" && text == "" {
			continue
		}
		out = append(out, Line{Stream: stream, Time: ts, Text: clean(text)})
	}
	return out
}

func looksLikeTime(s string) bool {
	if len(s) < 20 || len(s) > 40 {
		return false
	}
	_, err := time.Parse(time.RFC3339Nano, s)
	return err == nil
}

var ansi = regexp.MustCompile(`\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[@-_]`)

// clean drops terminal colour codes and other control characters (tabs
// stay), makes the text valid UTF-8 and cuts very long lines.
func clean(s string) string {
	s = ansi.ReplaceAllString(s, "")
	s = strings.ToValidUTF8(s, "\uFFFD")
	s = strings.Map(func(r rune) rune {
		if r == '\t' || r >= 0x20 && r != 0x7f && !(r >= 0x80 && r < 0xa0) {
			return r
		}
		return -1
	}, s)
	if len(s) > maxLineLen {
		cut := maxLineLen
		for cut > 0 && !utf8.RuneStart(s[cut]) {
			cut--
		}
		s = s[:cut] + "…"
	}
	return s
}

// limit keeps the newest lines that fit both the line count and the reply
// size.
func limit(lines []Line, n int) Logs {
	out := Logs{Lines: []Line{}}
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	size := 0
	start := len(lines)
	for start > 0 {
		l := lines[start-1]
		size += len(l.Text) + len(l.Time) + 16
		if size > maxReplyBytes {
			out.Truncated = true
			break
		}
		start--
	}
	out.Lines = append(out.Lines, lines[start:]...)
	return out
}

func unix(t time.Time) float64 { return float64(t.UnixMilli()) / 1000 }

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}
