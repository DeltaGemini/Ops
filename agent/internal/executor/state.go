// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// RollbackPoint is the image a container ran before its last pull.
type RollbackPoint struct {
	ImageRef string  `json:"image_ref"` // e.g. lscr.io/linuxserver/sonarr:latest
	ImageID  string  `json:"image_id"`  // sha256:… of the image it ran
	SavedAt  float64 `json:"saved_at"`
	Tag      string  `json:"tag"` // the extra tag that keeps the image from being pruned
}

// State survives restarts: the highest term seen (so a returning old
// primary stays refused), recent nonces (so a captured command can't be
// replayed after a restart) and rollback points.
type State struct {
	Term     int64                    `json:"term"`
	Nonces   map[string]float64       `json:"nonces"` // nonce → expiry (unix seconds)
	Rollback map[string]RollbackPoint `json:"rollback"`

	path string
	mu   sync.Mutex
}

// LoadState reads the state file, or starts empty if there is none.
func LoadState(path string) (*State, error) {
	s := &State{Nonces: map[string]float64{}, Rollback: map[string]RollbackPoint{}, path: path}
	b, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(b, s); err != nil {
		return nil, fmt.Errorf("state file %s is damaged: %w", path, err)
	}
	if s.Nonces == nil {
		s.Nonces = map[string]float64{}
	}
	if s.Rollback == nil {
		s.Rollback = map[string]RollbackPoint{}
	}
	return s, nil
}

// save writes the state atomically. Callers hold mu.
func (s *State) save() error {
	if s.path == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(s.path), 0o700); err != nil {
		return err
	}
	b, err := json.MarshalIndent(s, "", " ")
	if err != nil {
		return err
	}
	// Write, flush and rename, then flush the directory, so a power cut
	// can't leave an empty or old record behind (a replayed nonce or a
	// lower term would then be accepted).
	tmp := s.path + ".tmp"
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(b); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, s.path); err != nil {
		return err
	}
	if d, err := os.Open(filepath.Dir(s.path)); err == nil {
		_ = d.Sync()
		d.Close()
	}
	return nil
}

// Admit records the nonce and term of a command that passed every other
// check, refusing replays and older terms. It persists before returning,
// so nothing runs unless the record is on disk.
func (s *State) Admit(p *Payload, now time.Time, window time.Duration) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	t := float64(now.Unix())
	for n, exp := range s.Nonces {
		if exp < t {
			delete(s.Nonces, n)
		}
	}
	if p.Term < s.Term {
		return refuse("term %d is older than the current term %d", p.Term, s.Term)
	}
	if _, seen := s.Nonces[p.Nonce]; seen {
		return refuse("nonce already used (replayed command)")
	}
	if len(s.Nonces) >= 10000 {
		return refuse("too many recent commands; try again later")
	}
	s.Nonces[p.Nonce] = t + 2*window.Seconds()
	s.Term = p.Term
	return s.save()
}

func (s *State) CurrentTerm() int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.Term
}

func (s *State) SetRollback(container string, rp RollbackPoint) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.Rollback[container] = rp
	return s.save()
}

// ClearRollback forgets a container's rollback point (its image changed
// without one being kept, so the old point would go back too far).
func (s *State) ClearRollback(container string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, ok := s.Rollback[container]; !ok {
		return nil
	}
	delete(s.Rollback, container)
	return s.save()
}

// Rollbacks returns a copy of every rollback point, by container.
func (s *State) Rollbacks() map[string]RollbackPoint {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make(map[string]RollbackPoint, len(s.Rollback))
	for k, v := range s.Rollback {
		out[k] = v
	}
	return out
}

func (s *State) GetRollback(container string) (RollbackPoint, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	rp, ok := s.Rollback[container]
	return rp, ok
}

// Audit appends one JSON line per command to a log the hubs can't reach.
type Audit struct {
	path string
	mu   sync.Mutex
}

func NewAudit(path string) *Audit { return &Audit{path: path} }

// Entry is one audit line.
type Entry struct {
	Time      string `json:"time"`
	ID        string `json:"id,omitempty"`
	Hub       string `json:"hub,omitempty"`
	Term      int64  `json:"term,omitempty"`
	Command   string `json:"command,omitempty"`
	Container string `json:"container,omitempty"`
	Stack     string `json:"stack,omitempty"`
	Service   string `json:"service,omitempty"`
	Status    string `json:"status"`
	Error     string `json:"error,omitempty"`
	Preview   string `json:"preview,omitempty"`
	Before    string `json:"image_before,omitempty"`
	After     string `json:"image_after,omitempty"`
	Output    string `json:"output,omitempty"`
	Note      string `json:"note,omitempty"`
}

func (a *Audit) Write(e Entry) error {
	if a == nil || a.path == "" {
		return nil
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if err := os.MkdirAll(filepath.Dir(a.path), 0o700); err != nil {
		return err
	}
	f, err := os.OpenFile(a.path, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
	if err != nil {
		return err
	}
	defer f.Close()
	b, err := json.Marshal(e)
	if err != nil {
		return err
	}
	_, err = f.Write(append(b, '\n'))
	return err
}
