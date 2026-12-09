// SPDX-License-Identifier: AGPL-3.0-or-later

// Package executor runs a short allowlist of signed commands from a hub:
// preview, pull_image, redeploy_stack and rollback, each for one container,
// start_container, stop_container and restart_container (only when the
// executor's config turns them on), host_report, which only reads the host's security facts, wake, which
// sends one Wake-on-LAN packet, and shutdown and reboot, which power the node off or restart it (only when
// the config turns them on).
//
// Every command arrives as an envelope: the raw JSON payload, the hub's
// Ed25519 signature over exactly those bytes, and the hub's name. The
// executor checks the signature against the public keys in its own config,
// then that the command is for this node, recent, not seen before and from
// the current term or a newer one. Only then is anything run, and only
// through the deploy backend with values the executor builds itself: a
// request names a container, never a path, a compose command or an image.
package executor

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"time"

	"ops/agent/internal/hostreport"
	"ops/agent/internal/wol"
)

// Command names. Anything else is refused.
const (
	CmdPreview  = "preview"
	CmdPull     = "pull_image"
	CmdRedeploy = "redeploy_stack"
	CmdRollback = "rollback"
	// CmdHostReport reads failed SSH logins, pending updates and the
	// firewall's state, with fixed commands. It names no container and
	// changes nothing.
	CmdHostReport = "host_report"
	// CmdWake sends one Wake-on-LAN magic packet to a MAC address through a
	// private broadcast address. It names no container.
	CmdWake = "wake"
	// CmdStart, CmdStop and CmdRestart start, stop or restart one container
	// of a stack the backend manages. They are refused unless the config
	// sets container_control.
	CmdStart   = "start_container"
	CmdStop    = "stop_container"
	CmdRestart = "restart_container"
	// CmdSelfUpdate updates one of Ops's own containers (its agent or hub),
	// which carry the update's own connection: the executor pulls, answers,
	// then recreates the container on its own, checks that it starts and
	// rolls it back by itself if it doesn't.
	CmdSelfUpdate = "self_update"
	// CmdShutdown and CmdReboot power the node off or restart it, with
	// systemd, a few seconds after answering. They name no container and
	// are refused unless the config sets power_control.
	CmdShutdown = "shutdown"
	CmdReboot   = "reboot"
)

// isPower says whether a command powers the node off or restarts it.
func isPower(command string) bool { return command == CmdShutdown || command == CmdReboot }

// controlVerb is the docker container verb for each control command.
var controlVerb = map[string]string{CmdStart: "start", CmdStop: "stop", CmdRestart: "restart"}

// ProtocolVersion is the payload format this executor understands.
const ProtocolVersion = 1

// Envelope is what travels from the hub, through the agent, to the executor.
type Envelope struct {
	Payload string `json:"payload"` // base64 of the payload JSON bytes
	Sig     string `json:"sig"`     // base64 Ed25519 signature over those bytes
	Hub     string `json:"hub"`     // which trusted hub key to check against
}

// Payload is the signed command.
type Payload struct {
	V         int     `json:"v"`
	ID        string  `json:"id"`
	Hub       string  `json:"hub"`
	Term      int64   `json:"term"`
	IssuedAt  float64 `json:"issued_at"`
	Nonce     string  `json:"nonce"`
	Node      string  `json:"node"`
	Command   string  `json:"command"`
	Container string  `json:"container"`
	// Action is for preview only: which step to preview ("pull" or "up").
	Action string `json:"action,omitempty"`
	// Wake is for wake only: the machine to wake.
	Wake *WakeTarget `json:"wake,omitempty"`
}

// WakeTarget is a Wake-on-LAN target: a MAC address and the broadcast
// address to send the packet to.
type WakeTarget struct {
	MAC       string `json:"mac"`
	Broadcast string `json:"broadcast"`
}

// Result is the executor's answer.
type Result struct {
	ID      string `json:"id"`
	Status  string `json:"status"` // done | refused | failed
	Error   string `json:"error,omitempty"`
	Command string `json:"command,omitempty"`
	// Preview holds the exact command the backend would run.
	Preview string `json:"preview,omitempty"`
	// Output is the backend's log, shortened to MaxOutput bytes.
	Output      string `json:"output,omitempty"`
	ImageBefore string `json:"image_before,omitempty"`
	ImageAfter  string `json:"image_after,omitempty"`
	Stack       string `json:"stack,omitempty"`
	Service     string `json:"service,omitempty"`
	// NoRollback is set when the image the container ran can't be kept,
	// because Docker no longer has it; Note says so in words.
	NoRollback bool   `json:"no_rollback,omitempty"`
	Note       string `json:"note,omitempty"`
	// Unmanaged is set when the refusal is about the container itself
	// (the deploy backend doesn't manage it), so asking again won't help
	// until it is recreated differently.
	Unmanaged bool `json:"unmanaged,omitempty"`
	// Followers are containers sharing this one's network: in a preview,
	// those an update would recreate too; after a command, those recreated
	// or restarted with it.
	Followers []string `json:"followers,omitempty"`
	// Report is host_report's answer.
	Report *hostreport.Report `json:"report,omitempty"`
}

const MaxOutput = 64 * 1024

var (
	reID        = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)
	reContainer = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`)
	reName      = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)
)

// Refusal is a command the executor will not run; it is logged and
// answered with status "refused".
type Refusal struct {
	Reason    string
	Unmanaged bool // the deploy backend doesn't manage this container
}

func (r *Refusal) Error() string { return r.Reason }

func refuse(format string, a ...any) error { return &Refusal{Reason: fmt.Sprintf(format, a...)} }

// unmanaged refuses a container the deploy backend can't update.
func unmanaged(format string, a ...any) error {
	return &Refusal{Reason: fmt.Sprintf(format, a...), Unmanaged: true}
}

// Open checks the envelope's signature and decodes the payload. It does not
// check node, time, nonce or term; Executor does that with its state.
func Open(env Envelope, keys map[string]ed25519.PublicKey) (*Payload, error) {
	key, ok := keys[env.Hub]
	if !ok {
		return nil, refuse("no trusted key for hub %q", env.Hub)
	}
	raw, err := base64.StdEncoding.DecodeString(env.Payload)
	if err != nil || len(raw) == 0 || len(raw) > 16*1024 {
		return nil, refuse("payload is not valid base64 or has a bad size")
	}
	sig, err := base64.StdEncoding.DecodeString(env.Sig)
	if err != nil || len(sig) != ed25519.SignatureSize {
		return nil, refuse("signature is malformed")
	}
	if !ed25519.Verify(key, raw, sig) {
		return nil, refuse("signature does not match hub %q", env.Hub)
	}
	var p Payload
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, refuse("payload is not valid JSON")
	}
	if p.Hub != env.Hub {
		return nil, refuse("payload names hub %q but was signed by %q", p.Hub, env.Hub)
	}
	return &p, nil
}

// validate checks the payload's shape (not its freshness).
func (p *Payload) validate() error {
	switch {
	case p.V != ProtocolVersion:
		return refuse("unsupported protocol version %d", p.V)
	case !reID.MatchString(p.ID):
		return refuse("bad command id")
	case !reID.MatchString(p.Nonce) || len(p.Nonce) < 16:
		return refuse("bad nonce")
	case p.Term < 1:
		return refuse("bad term %d", p.Term)
	}
	if p.Command == CmdWake {
		if p.Container != "" || p.Action != "" || p.Wake == nil {
			return refuse("wake takes a target and no container or action")
		}
		if _, err := wol.ParseMAC(p.Wake.MAC); err != nil {
			return refuse("wake: %v", err)
		}
		if _, err := wol.Broadcast(p.Wake.Broadcast); err != nil {
			return refuse("wake: %v", err)
		}
		return nil
	}
	if p.Wake != nil {
		return refuse("only wake takes a wake target")
	}
	if p.Command == CmdHostReport {
		if p.Container != "" || p.Action != "" {
			return refuse("host_report takes no container and no action")
		}
		return nil
	}
	if isPower(p.Command) {
		if p.Container != "" || p.Action != "" {
			return refuse("%s takes no container and no action", p.Command)
		}
		return nil
	}
	if !reContainer.MatchString(p.Container) {
		return refuse("bad container name")
	}
	switch p.Command {
	case CmdPreview:
		if p.Action != "pull" && p.Action != "up" {
			return refuse("preview needs action pull or up")
		}
	case CmdPull, CmdRedeploy, CmdRollback, CmdStart, CmdStop, CmdRestart, CmdSelfUpdate:
		if p.Action != "" {
			return refuse("%s takes no action", p.Command)
		}
	default:
		return refuse("command %q is not allowed", p.Command)
	}
	return nil
}

func (p *Payload) issued() time.Time {
	sec := int64(p.IssuedAt)
	return time.Unix(sec, int64((p.IssuedAt-float64(sec))*1e9))
}

// ParseKey reads a base64 Ed25519 public key.
func ParseKey(s string) (ed25519.PublicKey, error) {
	b, err := base64.StdEncoding.DecodeString(s)
	if err != nil || len(b) != ed25519.PublicKeySize {
		return nil, errors.New("not a base64 Ed25519 public key")
	}
	return ed25519.PublicKey(b), nil
}
