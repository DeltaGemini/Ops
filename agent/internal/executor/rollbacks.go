// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"fmt"
	"log/slog"
	"sort"
	"time"
)

// ExpireEvery is how often the executor looks for rollback copies to release.
var ExpireEvery = time.Hour

// CmdExpireRollback names the executor's own release of a rollback copy in
// the audit log. It is not a command a hub can send.
const CmdExpireRollback = "expire_rollback"

// ExpireRollbacks releases rollback copies older than RollbackKeep, but
// only for a container that runs a newer image than the kept one and is
// running and healthy (or has no health check). Anything else (stopped,
// restarting, unhealthy, gone, or rolled back to the kept image) keeps its
// copy. Releasing removes the ops-rollback tag; Docker deletes the image
// only when no container uses it and it has no other name. Each release
// goes to the audit log. It returns the containers whose copies it
// released.
func (e *Executor) ExpireRollbacks(ctx context.Context) []string {
	if e.RollbackKeep <= 0 || e.Backend == nil {
		return nil
	}
	e.run.Lock()
	defer e.run.Unlock()
	now := e.now()
	points := e.State.Rollbacks()
	names := make([]string, 0, len(points))
	for name := range points {
		names = append(names, name)
	}
	sort.Strings(names)
	var released []string
	for _, name := range names {
		rp := points[name]
		age := now.Sub(time.Unix(int64(rp.SavedAt), 0))
		if age < e.RollbackKeep || rp.Tag == "" {
			continue
		}
		state, health, err := e.Backend.Health(ctx, name)
		if err != nil || state != "running" || (health != "" && health != "healthy") {
			continue
		}
		t, err := e.Backend.Resolve(ctx, name)
		if err != nil || t.ImageID == "" || t.ImageID == rp.ImageID {
			continue
		}
		entry := Entry{Command: CmdExpireRollback, Container: name, Stack: t.Stack, Service: t.Service, Before: rp.ImageID, After: t.ImageID}
		if err := e.Backend.Untag(ctx, rp.Tag); err != nil {
			// Tried again at the next round; logged, not audited, so a
			// lasting problem doesn't fill the audit log.
			slog.Warn("couldn't release a rollback copy", "container", name, "error", err)
			continue
		}
		if err := e.State.ClearRollback(name); err != nil {
			entry.Status, entry.Error = "failed", "tag removed, but the rollback point couldn't be forgotten: "+err.Error()
			e.audit(entry)
			continue
		}
		entry.Status = "done"
		entry.Note = fmt.Sprintf("rollback copy %s released after %d days: the container runs its newer image and is healthy", rp.Tag, int(age.Hours()/24))
		e.audit(entry)
		released = append(released, name)
	}
	return released
}

// RunExpiry calls ExpireRollbacks soon after start and then every
// ExpireEvery, until ctx ends.
func (e *Executor) RunExpiry(ctx context.Context, log *slog.Logger) {
	if e.RollbackKeep <= 0 {
		return
	}
	timer := time.NewTimer(time.Minute)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
		}
		rctx, cancel := context.WithTimeout(ctx, CommandTimeout)
		if done := e.ExpireRollbacks(rctx); len(done) > 0 {
			log.Info("released rollback copies", "containers", done)
		}
		cancel()
		timer.Reset(ExpireEvery)
	}
}
