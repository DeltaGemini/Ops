// SPDX-License-Identifier: AGPL-3.0-or-later

package executor

import (
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"ops/agent/internal/hostreport"
	"ops/agent/internal/wol"
)

// Config is read from /etc/ops-executor/config.json. It holds only public
// keys: nothing in it is secret.
type Config struct {
	Node      string            `json:"node"`
	HubKeys   map[string]string `json:"hub_keys"`
	Socket    string            `json:"socket"`
	SocketGID int               `json:"socket_gid"`
	State     string            `json:"state"`
	AuditLog  string            `json:"audit_log"`
	Backend   string            `json:"backend"`
	// ComposeRoots lists the folders whose compose projects the "compose"
	// backend may deploy. With the "omv" backend it is optional: containers
	// OpenMediaVault doesn't manage are then updated with plain Docker
	// Compose when their project lies under one of these folders.
	ComposeRoots []string `json:"compose_roots"`
	MaxSkew      int      `json:"max_skew_seconds"`
	// ContainerControl allows start_container, stop_container and
	// restart_container. Off unless the owner turns it on.
	ContainerControl bool `json:"container_control"`
	// PowerControl allows shutdown and reboot of the node. Off unless the
	// owner turns it on.
	PowerControl bool `json:"power_control"`
	// RollbackKeepDays is how long a rollback copy is kept before it is
	// released, as long as the updated container runs and is healthy (7
	// by default; 0 keeps every copy until the container's next update).
	RollbackKeepDays *int `json:"rollback_keep_days"`
}

const (
	DefaultConfig = "/etc/ops-executor/config.json"
	defaultSocket = "/run/ops-executor/executor.sock"
	defaultState  = "/var/lib/ops-executor/state.json"
	defaultAudit  = "/var/log/ops-executor/audit.log"
	// CommandTimeout bounds one pull or up, including OpenMediaVault's job.
	CommandTimeout = 30 * time.Minute
	// DefaultRollbackKeepDays: rollback copies are released after this
	// many days once the updated container runs and is healthy.
	DefaultRollbackKeepDays = 7
	// PowerDelay is how long the executor waits, after answering a shutdown
	// or reboot, before asking systemd for it, so the answer reaches the hub.
	PowerDelay = 5 * time.Second
)

// LoadConfig reads and checks the config file.
func LoadConfig(path string) (*Config, map[string]ed25519.PublicKey, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, nil, err
	}
	var c Config
	if err := json.Unmarshal(b, &c); err != nil {
		return nil, nil, fmt.Errorf("%s: %w", path, err)
	}
	if c.Socket == "" {
		c.Socket = defaultSocket
	}
	if c.State == "" {
		c.State = defaultState
	}
	if c.AuditLog == "" {
		c.AuditLog = defaultAudit
	}
	if c.Backend == "" {
		c.Backend = "omv"
	}
	if c.MaxSkew == 0 {
		c.MaxSkew = 120
	}
	if c.RollbackKeepDays == nil {
		d := DefaultRollbackKeepDays
		c.RollbackKeepDays = &d
	}
	if *c.RollbackKeepDays < 0 || *c.RollbackKeepDays > 365 {
		return nil, nil, fmt.Errorf("%s: rollback_keep_days must be 0 (keep until the next update) to 365", path)
	}
	if !reName.MatchString(c.Node) {
		return nil, nil, fmt.Errorf("%s: node must be the node's name as the hub knows it", path)
	}
	if c.MaxSkew < 10 || c.MaxSkew > 600 {
		return nil, nil, fmt.Errorf("%s: max_skew_seconds must be 10 to 600", path)
	}
	switch c.Backend {
	case "omv":
	case "compose":
		if len(c.ComposeRoots) == 0 {
			return nil, nil, fmt.Errorf("%s: the compose backend needs compose_roots: 1 to 16 folders whose stacks Ops may deploy", path)
		}
	case "none":
		// A node without containers to update: only host_report, wake,
		// and shutdown and reboot when power_control is on.
		if len(c.ComposeRoots) > 0 {
			return nil, nil, fmt.Errorf("%s: backend none takes no compose_roots", path)
		}
	default:
		return nil, nil, fmt.Errorf("%s: backend %q is not supported (omv, compose or none)", path, c.Backend)
	}
	if len(c.ComposeRoots) > 16 {
		return nil, nil, fmt.Errorf("%s: compose_roots lists more than 16 folders", path)
	}
	for _, r := range c.ComposeRoots {
		if !cleanAbs(r) || r == "/" {
			return nil, nil, fmt.Errorf("%s: compose_roots entry %q must be an absolute, clean folder other than /", path, r)
		}
	}
	if len(c.HubKeys) == 0 {
		return nil, nil, fmt.Errorf("%s: hub_keys lists no hub", path)
	}
	keys := map[string]ed25519.PublicKey{}
	for name, s := range c.HubKeys {
		k, err := ParseKey(strings.TrimSpace(s))
		if err != nil {
			return nil, nil, fmt.Errorf("%s: hub %q: %w", path, name, err)
		}
		keys[name] = k
	}
	return &c, keys, nil
}

// Executor checks and runs commands, one at a time.
type Executor struct {
	Node    string
	Keys    map[string]ed25519.PublicKey
	Window  time.Duration
	State   *State
	Audit   *Audit
	Backend Backend
	// Host reads the host report; nil refuses host_report.
	Host *hostreport.Reader
	// Wake sends a Wake-on-LAN packet; nil means wol.Send.
	Wake func(mac, broadcast string) error
	// ContainerControl allows starting, stopping and restarting containers.
	ContainerControl bool
	// PowerControl allows shutdown and reboot.
	PowerControl bool
	// RollbackKeep is how long a rollback copy is kept (see
	// ExpireRollbacks); zero keeps it until the next update.
	RollbackKeep time.Duration
	// Power asks the system to power off or reboot (CmdShutdown or
	// CmdReboot); nil means systemctl poweroff or reboot.
	Power func(command string) error
	// PowerWait is the pause between answering and powering off; zero
	// means PowerDelay.
	PowerWait time.Duration
	Now       func() time.Time

	run      sync.Mutex
	self     sync.WaitGroup
	powering atomic.Bool
	powered  sync.WaitGroup
}

var reTagPart = regexp.MustCompile(`[^a-z0-9._-]+`)

// RollbackTag is the extra tag that keeps a container's previous image from
// being pruned, so a rollback has something to go back to.
func RollbackTag(container string) string {
	name := strings.Trim(reTagPart.ReplaceAllString(strings.ToLower(container), "-"), "._-")
	if name == "" {
		name = "container"
	}
	return "ops-rollback/" + name + ":previous"
}

func (e *Executor) now() time.Time {
	if e.Now != nil {
		return e.Now()
	}
	return time.Now()
}

// Handle checks one envelope and, if it passes, runs it. Every outcome,
// refusals included, goes to the audit log.
func (e *Executor) Handle(ctx context.Context, env Envelope) Result {
	p, err := e.check(env)
	if err != nil {
		res := Result{Status: "refused", Error: err.Error()}
		entry := Entry{Hub: env.Hub, Status: res.Status, Error: res.Error}
		if p != nil {
			res.ID, res.Command = p.ID, p.Command
			entry.ID, entry.Term, entry.Command, entry.Container = p.ID, p.Term, p.Command, p.Container
		}
		e.audit(entry)
		return res
	}
	if p.Command == CmdWake {
		// One UDP datagram; it doesn't wait for an update in progress.
		send := e.Wake
		if send == nil {
			send = wol.Send
		}
		res := Result{ID: p.ID, Command: p.Command, Status: "done"}
		res.Note = "wake-up packet for " + p.Wake.MAC + " sent to " + p.Wake.Broadcast + ":9"
		if err := send(p.Wake.MAC, p.Wake.Broadcast); err != nil {
			res.Status, res.Error, res.Note = "failed", err.Error(), ""
		}
		e.audit(Entry{ID: p.ID, Hub: p.Hub, Term: p.Term, Command: p.Command, Status: res.Status,
			Error: res.Error, Note: res.Note})
		return res
	}
	if isPower(p.Command) {
		res := e.powerOff(p)
		e.audit(Entry{ID: p.ID, Hub: p.Hub, Term: p.Term, Command: p.Command, Status: res.Status,
			Error: res.Error, Note: res.Note})
		return res
	}
	if p.Command == CmdHostReport {
		// Read-only, so it doesn't wait for an update in progress.
		res := Result{ID: p.ID, Command: p.Command}
		if e.Host == nil {
			res.Status, res.Error = "refused", "this executor doesn't read host reports"
		} else {
			rep := e.Host.Read(ctx)
			res.Status, res.Report = "done", &rep
			if len(rep.Problems) > 0 {
				res.Note = strings.Join(rep.Problems, "; ")
			}
		}
		e.audit(Entry{ID: p.ID, Hub: p.Hub, Term: p.Term, Command: p.Command, Status: res.Status,
			Error: res.Error, Note: res.Note})
		return res
	}
	e.run.Lock()
	defer e.run.Unlock()
	ctx, cancel := context.WithTimeout(ctx, CommandTimeout)
	defer cancel()
	res := e.dispatch(ctx, p)
	res.ID, res.Command = p.ID, p.Command
	e.audit(Entry{
		ID: p.ID, Hub: p.Hub, Term: p.Term, Command: p.Command, Container: p.Container,
		Stack: res.Stack, Service: res.Service, Status: res.Status, Error: res.Error,
		Preview: res.Preview, Before: res.ImageBefore, After: res.ImageAfter, Output: res.Output,
		Note: res.Note,
	})
	return res
}

// powerOff answers a shutdown or reboot, then asks systemd for it after
// PowerWait. It is refused while an update runs (a node switched off
// halfway through a redeploy could come back with a stack half updated),
// and no update starts once it is accepted.
func (e *Executor) powerOff(p *Payload) Result {
	res := Result{ID: p.ID, Command: p.Command, Status: "refused"}
	if !e.PowerControl {
		res.Error = "shutting down and rebooting is turned off on this node (power_control in the executor's config)"
		return res
	}
	if e.powering.Load() {
		res.Error = "this node is already shutting down or rebooting"
		return res
	}
	if !e.run.TryLock() {
		res.Error = "an update is running on this node; try again when it has finished"
		return res
	}
	if !e.powering.CompareAndSwap(false, true) {
		e.run.Unlock()
		res.Error = "this node is already shutting down or rebooting"
		return res
	}
	wait := e.PowerWait
	if wait <= 0 {
		wait = PowerDelay
	}
	verb := "shutting down"
	if p.Command == CmdReboot {
		verb = "rebooting"
	}
	res.Status, res.Note = "done", fmt.Sprintf("%s in %.0f seconds", verb, wait.Seconds())
	power := e.Power
	if power == nil {
		power = systemPower
	}
	e.powered.Add(1)
	go func() {
		defer e.powered.Done()
		time.Sleep(wait)
		if err := power(p.Command); err != nil {
			e.audit(Entry{ID: p.ID, Hub: p.Hub, Term: p.Term, Command: p.Command, Status: "failed",
				Error: "systemd refused: " + err.Error()})
			e.powering.Store(false)
			e.run.Unlock()
		}
		// On success the system is going down: updates stay locked out.
	}()
	return res
}

// WaitPower waits for an accepted shutdown or reboot to be handed to the
// system (for tests).
func (e *Executor) WaitPower() { e.powered.Wait() }

// systemPower runs systemctl poweroff or systemctl reboot.
func systemPower(command string) error {
	verb := "poweroff"
	if command == CmdReboot {
		verb = "reboot"
	}
	cmd := exec.Command("systemctl", verb)
	cmd.Env = []string{"PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C.UTF-8"}
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%v %s", err, strings.TrimSpace(string(out)))
	}
	return nil
}

func (e *Executor) audit(entry Entry) {
	entry.Time = e.now().UTC().Format(time.RFC3339)
	if err := e.Audit.Write(entry); err != nil {
		fmt.Fprintf(os.Stderr, "ops-executor: can't write the audit log: %v\n", err)
	}
}

// check runs every test before anything is executed. It returns the
// payload, when it could be read, even on refusal, for the audit log.
func (e *Executor) check(env Envelope) (*Payload, error) {
	p, err := Open(env, e.Keys)
	if err != nil {
		return nil, err
	}
	if err := p.validate(); err != nil {
		return p, err
	}
	if p.Node != e.Node {
		return p, refuse("command is for node %q, this is %q", p.Node, e.Node)
	}
	skew := math.Abs(e.now().Sub(p.issued()).Seconds())
	if skew > e.Window.Seconds() {
		return p, refuse("command is %.0f s away from this node's clock (limit %.0f s); check the clocks", skew, e.Window.Seconds())
	}
	if err := e.State.Admit(p, e.now(), e.Window); err != nil {
		return p, err
	}
	return p, nil
}

func outcome(res Result, out string, err error) Result {
	if len(out) > MaxOutput {
		out = out[:MaxOutput] + "\n… (shortened)"
	}
	res.Output = out
	if err != nil {
		var r *Refusal
		if errors.As(err, &r) {
			res.Status, res.Unmanaged = "refused", r.Unmanaged
		} else {
			res.Status = "failed"
		}
		res.Error = err.Error()
		return res
	}
	res.Status = "done"
	return res
}

func (e *Executor) dispatch(ctx context.Context, p *Payload) Result {
	b := e.Backend
	t, err := b.Resolve(ctx, p.Container)
	if err != nil {
		return outcome(Result{}, "", err)
	}
	res := Result{Stack: t.Stack, Service: t.Service, ImageBefore: t.ImageID}
	switch p.Command {
	case CmdPreview:
		cmd, err := b.Preview(ctx, t, p.Action)
		res.Preview = cmd
		if err == nil && p.Action == "up" {
			if fs, ferr := b.Followers(ctx, t.Container); ferr == nil && len(fs) > 0 {
				res.Followers = fs
				res.Preview += "\nthen recreates " + strings.Join(fs, ", ") + " (sharing " + t.Container + "'s network)"
			}
		}
		if err == nil && p.Action == "pull" && !strings.Contains(t.ImageRef, "@") {
			has, herr := b.HasImage(ctx, t.ImageID)
			if herr != nil {
				return outcome(res, "", herr)
			}
			if !has {
				res.NoRollback, res.Note = true, noRollbackNote
			}
		}
		return outcome(res, "", err)

	case CmdPull:
		return e.pull(ctx, t, res)

	case CmdSelfUpdate:
		if !isSelfImage(t.ImageRef) {
			return outcome(res, "", refuse("self_update is only for Ops's own agent and hub; %s runs %s", t.Container, t.ImageRef))
		}
		if strings.Contains(t.ImageRef, "@") {
			return outcome(res, "", unmanaged("%s is pinned by digest; change it in your deploy tool", t.Container))
		}
		res = e.pull(ctx, t, res)
		if res.Status != "done" || res.ImageAfter == "" || res.ImageAfter == t.ImageID {
			return res
		}
		if res.NoRollback {
			return outcome(res, res.Output, refuse("pulled, but the image %s runs is gone, so there would be nothing to roll back to; recreate it in your deploy tool", t.Container))
		}
		// The answer has to reach the hub before the agent (or the hub)
		// goes away, so the container is recreated after this returns.
		e.self.Add(1)
		go e.finishSelf(p, t, res.ImageAfter)
		res.Note = "Pulled. The executor now recreates " + t.Container + " by itself, checks that it starts, and rolls it back if it doesn't."
		return res

	case CmdRedeploy:
		followers := e.followers(ctx, t.Container)
		out, err := b.Up(ctx, t)
		if err != nil {
			return outcome(res, out, err)
		}
		return e.rejoin(ctx, e.after(ctx, res, out, t.Container), t.Container, followers, "recreate")

	case CmdStart, CmdStop, CmdRestart:
		if !e.ContainerControl {
			return outcome(res, "", refuse("starting and stopping containers is turned off on this node (container_control in the executor's config)"))
		}
		if p.Command == CmdStop && isSelfImage(t.ImageRef) {
			return outcome(res, "", refuse("Ops won't stop its own agent or hub: nothing could start it again from Ops"))
		}
		out, err := b.Control(ctx, t, controlVerb[p.Command])
		res = outcome(res, out, err)
		if err == nil && p.Command != CmdStop {
			// Containers sharing its network lost it when it stopped.
			res = e.rejoin(ctx, res, t.Container, e.followers(ctx, t.Container), "restart")
		}
		return res

	case CmdRollback:
		rp, ok := e.State.GetRollback(t.Container)
		if !ok {
			why := ""
			if e.RollbackKeep > 0 {
				why = fmt.Sprintf(" (a rollback copy is released %d days after an update that runs without problems)", int(e.RollbackKeep.Hours()/24))
			}
			return outcome(res, "", refuse("no earlier image is kept for %s%s", t.Container, why))
		}
		if rp.ImageRef != t.ImageRef {
			return outcome(res, "", refuse("%s now uses %s, not %s; roll back in your deploy tool", t.Container, t.ImageRef, rp.ImageRef))
		}
		if rp.ImageID == t.ImageID {
			return outcome(res, "", refuse("%s already runs the kept image", t.Container))
		}
		if err := b.Tag(ctx, rp.ImageID, t.ImageRef); err != nil {
			return outcome(res, "", err)
		}
		followers := e.followers(ctx, t.Container)
		out, err := b.Up(ctx, t)
		if err != nil {
			return outcome(res, out, err)
		}
		return e.rejoin(ctx, e.after(ctx, res, out, t.Container), t.Container, followers, "recreate")
	}
	return outcome(res, "", refuse("command %q is not allowed", p.Command))
}

// pull pulls a container's image and keeps the image it runs now for a
// rollback.
func (e *Executor) pull(ctx context.Context, t Target, res Result) Result {
	b := e.Backend
	out, err := b.Pull(ctx, t)
	if err != nil {
		return outcome(res, out, err)
	}
	if strings.Contains(t.ImageRef, "@") {
		return outcome(res, out, nil) // pinned by digest: nothing to keep
	}
	after, err := b.ImageID(ctx, t.ImageRef)
	if err != nil {
		return outcome(res, out, err)
	}
	res.ImageAfter = after
	if after != t.ImageID {
		has, err := b.HasImage(ctx, t.ImageID)
		if err != nil {
			return outcome(res, out, fmt.Errorf("pulled, but couldn't check the previous image: %w", err))
		}
		if !has {
			// Nothing left to keep (the preview said so). Forget any
			// older point: it would go back further than the person thinks.
			if err := e.State.ClearRollback(t.Container); err != nil {
				return outcome(res, out, err)
			}
			res.NoRollback, res.Note = true, noRollbackNote
			return outcome(res, out, nil)
		}
		// Keep the image the container runs now, for rollback.
		tag := RollbackTag(t.Container)
		if err := b.Tag(ctx, t.ImageID, tag); err != nil {
			return outcome(res, out, fmt.Errorf("pulled, but couldn't keep the previous image: %w", err))
		}
		rp := RollbackPoint{ImageRef: t.ImageRef, ImageID: t.ImageID, Tag: tag, SavedAt: float64(e.now().Unix())}
		if err := e.State.SetRollback(t.Container, rp); err != nil {
			return outcome(res, out, fmt.Errorf("pulled, but couldn't record the rollback point: %w", err))
		}
	}
	return outcome(res, out, nil)
}

// Self updates: how long after answering the executor waits before it
// recreates the container, and how long the new one has to come up.
var (
	SelfDelay = 3 * time.Second
	SelfWait  = 3 * time.Minute
	selfPoll  = 3 * time.Second
)

// finishSelf recreates one of Ops's own containers after self_update has
// answered, waits for it to run (and pass its health check, if it has
// one), and rolls it back to the kept image if it doesn't. Every step goes
// to the audit log. It holds the run lock, so other commands wait.
func (e *Executor) finishSelf(p *Payload, t Target, want string) {
	defer e.self.Done()
	time.Sleep(SelfDelay)
	e.run.Lock()
	defer e.run.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), CommandTimeout)
	defer cancel()
	entry := Entry{ID: p.ID, Hub: p.Hub, Term: p.Term, Command: CmdSelfUpdate, Container: t.Container, Stack: t.Stack, Service: t.Service,
		Before: t.ImageID, After: want}
	out, err := e.Backend.Up(ctx, t)
	if err == nil {
		err = e.waitHealthy(ctx, t.Container)
	}
	if err == nil {
		entry.Status, entry.Note, entry.Output = "done", "recreated with the new image and running", out
		e.audit(entry)
		return
	}
	// Roll back to the image it ran before.
	reason := err.Error()
	rp, ok := e.State.GetRollback(t.Container)
	if !ok || rp.ImageID != t.ImageID {
		entry.Status, entry.Error, entry.Output = "failed", reason+"; no kept image to roll back to", out
		e.audit(entry)
		return
	}
	if terr := e.Backend.Tag(ctx, rp.ImageID, t.ImageRef); terr != nil {
		entry.Status, entry.Error = "failed", reason+"; rollback failed: "+terr.Error()
		e.audit(entry)
		return
	}
	out2, uerr := e.Backend.Up(ctx, t)
	if uerr == nil {
		uerr = e.waitHealthy(ctx, t.Container)
	}
	entry.Output = out + "\n" + out2
	if uerr != nil {
		entry.Status, entry.Error = "failed", reason+"; rollback didn't start either: "+uerr.Error()
	} else {
		entry.Status, entry.Error, entry.Note, entry.After = "failed", reason, "rolled back to the previous image", rp.ImageID
	}
	e.audit(entry)
}

// waitHealthy waits until a container runs and its health check (if any)
// passes.
func (e *Executor) waitHealthy(ctx context.Context, container string) error {
	deadline := time.Now().Add(SelfWait)
	last := "not seen"
	for {
		state, health, err := e.Backend.Health(ctx, container)
		if err == nil {
			last = state
			if health != "" {
				last += " (" + health + ")"
			}
			if state == "running" && (health == "" || health == "healthy") {
				return nil
			}
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("%s didn't start within %s: %s", container, SelfWait, last)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(selfPoll):
		}
	}
}

// WaitSelf waits for self updates still running in the background (tests,
// and a clean shutdown).
func (e *Executor) WaitSelf() { e.self.Wait() }

// isSelfImage says whether an image reference is Ops's own agent or hub.
func isSelfImage(ref string) bool {
	repo := strings.SplitN(ref, "@", 2)[0]
	name := repo[strings.LastIndex(repo, "/")+1:]
	name = strings.SplitN(name, ":", 2)[0]
	return name == "ops-agent" || name == "ops-hub"
}

const noRollbackNote = "Rollback won't be possible: the image this container runs has already been removed from Docker (the container kept running on its own copy)."

// followers lists the containers sharing this one's network, or none if
// Docker can't say (the update goes ahead; rejoin can't help them then).
func (e *Executor) followers(ctx context.Context, container string) []string {
	fs, err := e.Backend.Followers(ctx, container)
	if err != nil {
		return nil
	}
	return fs
}

// rejoin recreates (after a recreate) or restarts (after a start or restart)
// the containers that share the leader's network, so they join its new
// network. The leader's own result stands; problems go into the note.
func (e *Executor) rejoin(ctx context.Context, res Result, leader string, followers []string, how string) Result {
	if res.Status != "done" || len(followers) == 0 {
		return res
	}
	past := map[string]string{"recreate": "recreated", "restart": "restarted"}[how]
	var done, notes []string
	for _, f := range followers {
		ft, err := e.Backend.Resolve(ctx, f)
		var out string
		if err == nil {
			if how == "recreate" {
				out, err = e.Backend.Recreate(ctx, ft)
			} else {
				out, err = e.Backend.Control(ctx, ft, "restart")
			}
		}
		if out != "" && len(res.Output) < MaxOutput {
			res.Output = strings.TrimSpace(res.Output + "\n" + out)
		}
		if err != nil {
			notes = append(notes, fmt.Sprintf("%s shares %s's network but couldn't be %s (%s); %s it in your deploy tool", f, leader, past, err.Error(), how))
			continue
		}
		done = append(done, f)
	}
	res.Followers = done
	if len(done) > 0 {
		notes = append([]string{fmt.Sprintf("Also %s %s, which share%s %s's network.", past, strings.Join(done, ", "), map[bool]string{true: "s", false: ""}[len(done) == 1], leader)}, notes...)
	}
	if res.Note != "" {
		notes = append([]string{res.Note}, notes...)
	}
	res.Note = strings.Join(notes, " ")
	if len(res.Output) > MaxOutput {
		res.Output = res.Output[:MaxOutput]
	}
	return res
}

// after records which image the container runs once it was recreated.
func (e *Executor) after(ctx context.Context, res Result, out, container string) Result {
	if t, err := e.Backend.Resolve(ctx, container); err == nil {
		res.ImageAfter = t.ImageID
	}
	return outcome(res, out, nil)
}
