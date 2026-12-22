# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signed commands to executors (update jobs built from them are in ops_hub.jobs).

The primary hub signs each command with its Ed25519 key
(`command-signing.key` in the data directory) and sends it to the node's
agent, which hands it to the local executor. The executor checks the
signature against the public key in its own config, then the node name,
time, nonce and term, and answers with a result. Only the primary sends
commands; a standby refuses.

An update of a container is three steps: `pull_image`, `redeploy_stack`,
and a health check (the container is running again and not unhealthy, as
the agent reports it; a one-shot container that had finished with exit
code 0 must finish with exit code 0 again). Before any update, the web UI asks for a preview:
the exact compose commands OpenMediaVault would run, which you confirm.

Containers from one compose stack on one node update as a group, unless
the owner set that stack to one at a time: every image is pulled before
anything restarts (a failed pull leaves the whole stack as it was), then
the group is redeployed in the stack's start order and health-checked
together, and if any of them fails, every member whose image changed is
rolled back, so the stack never ends up half updated.

Starting, stopping and restarting a container are one step each
(`start_container`, `stop_container`, `restart_container`), confirmed in the
web UI and recorded in the same job history. A start or restart then waits
for the container to be healthy; a stop waits for it to stop. The executor
refuses them unless its config turns container control on.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .db import serialized
from .security import load_or_create_secret

log = logging.getLogger("ops.commands")

KEY_FILE = "command-signing.key"
PREVIEW_TIMEOUT = 60.0
STEP_TIMEOUT = 31 * 60.0  # the executor allows 30 minutes per step
MAX_OUTPUT = 8 * 1024
MAX_JOBS = 200
MAX_ITEMS = 50


class CommandError(Exception):
    """A command could not be sent (node offline, no executor, standby)."""


def load_signing_key(path) -> Ed25519PrivateKey:
    seed = load_or_create_secret(path)[:32]
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


# Ops's own images. Recreating them cuts the very connection (agent) or
# process (hub) an update runs through, so the executor does it with
# self_update: it answers first, then recreates the container by itself,
# checks that it starts and rolls it back if it doesn't. They are updated
# only when the owner asks, never by an automatic policy.
SELF_IMAGES = ("ops-agent", "ops-hub")
SELF_REASON = "Ops updates its own agent and hub only when you ask, never automatically"
SELF_ROLLBACK_REASON = ("Ops's own agent and hub are rolled back by the executor itself when a new image doesn't "
                        "start; to go back by hand, use your deploy backend")
SELF_OLD_EXECUTOR = "the executor on this node is too old to update Ops itself; install executor 0.14 or later"
# Containers the deploy backend can't update (not managed by it, pinned by
# digest), as the executor said in a preview: key -> {id, reason, at}. Kept
# until the container is recreated (its ID changes) or for a day (the
# executor's config may change), and forgotten on Check now.
UNMANAGED_SETTING = "update_unmanaged"
UNMANAGED_TTL = 86400.0
DIGEST_REASON = "It's pinned by digest in your deploy backend, so updating can't move it"
# Markers of the same refusals from executors before 0.14, which don't say
# "unmanaged" in their answer.
_UNMANAGED_TEXT = ("not managed by OpenMediaVault", "was not started by docker compose", "compose_roots")


def _key(node: str, name: str) -> str:
    return f"container:{node}/{name}"


def is_unmanaged(result: dict[str, Any]) -> bool:
    if result.get("status") != "refused":
        return False
    return bool(result.get("unmanaged")) or any(t in str(result.get("error")) for t in _UNMANAGED_TEXT)


# Container control: start, stop and restart.
CONTROL_KINDS = ("start", "stop", "restart")
CONTROL_HUB_REASON = "Ops can't start, stop or restart its own hub from the dashboard; use your deploy backend"
CONTROL_AGENT_REASON = "Ops won't stop its own agent: nothing could start it again from the dashboard"


def control_why_not(image: str | None, action: str) -> str | None:
    """Why this container can't be started, stopped or restarted from Ops."""
    if not is_self_image(image):
        return None
    name = str(image).split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]
    if name == "ops-hub":
        return CONTROL_HUB_REASON
    return CONTROL_AGENT_REASON if action == "stop" else None


def is_self_image(image: str | None) -> bool:
    if not image or image.startswith("sha256:"):
        return False
    repo = image.split("@", 1)[0]
    name = repo.rsplit("/", 1)[-1].split(":", 1)[0]
    return name in SELF_IMAGES


# Vulnerability scanners. Their update policy is the owner's choice, but an
# automatic one comes with a warning: compromised scanner releases have been
# published through official channels before (CVE-2026-33634).
SCANNER_IMAGES = ("aquasec/trivy", "aquasecurity/trivy", "anchore/grype")
SCANNER_WARNING = ("This is the vulnerability scanner. Updating it automatically installs each new release without "
                   "you checking it first; a compromised release (as happened with Trivy 0.69.4 to 0.69.6) would be "
                   "installed too. Ops still refuses the known compromised releases.")


def is_scanner_image(image: str | None) -> bool:
    if not image or image.startswith("sha256:"):
        return False
    repo = image.split("@", 1)[0].lower()
    if ":" in repo.rsplit("/", 1)[-1]:
        repo = repo.rsplit(":", 1)[0]
    return any(repo == s or repo.endswith("/" + s) for s in SCANNER_IMAGES)


def policy_fixed(image: str | None) -> str | None:
    """Why this container must stay on the manual policy, or None."""
    return SELF_REASON if is_self_image(image) else None


def policy_warning(image: str | None, policy: str) -> str | None:
    """A warning to show with this policy, or None."""
    return SCANNER_WARNING if policy != "manual" and is_scanner_image(image) else None


def split_key(key: str) -> tuple[str, str] | None:
    """'container:node/name' → (node, name)."""
    if not key.startswith("container:") or "/" not in key:
        return None
    node, _, name = key.removeprefix("container:").partition("/")
    return (node, name) if node and name else None


@dataclass
class CommandBus:
    state: Any
    signer: Ed25519PrivateKey  # the hub's command-signing key
    pending: dict[str, asyncio.Future] = field(default_factory=dict)
    # Containers the probe asked about: key -> (container ID, when).
    asked: dict[str, tuple[str, float]] = field(default_factory=dict)

    def envelope(self, node: str, command: str, container: str, action: str | None = None,
                 wake: dict[str, str] | None = None) -> tuple[str, dict]:
        payload: dict[str, Any] = {
            "v": 1,
            "id": uuid.uuid4().hex,
            "hub": self.state.settings.hub_name,
            "term": self.state.db.term,
            "issued_at": round(time.time(), 3),
            "nonce": secrets.token_urlsafe(18),
            "node": node,
            "command": command,
            "container": container,
        }
        if action:
            payload["action"] = action
        if wake:
            payload["wake"] = {"mac": wake["mac"], "broadcast": wake["broadcast"]}
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return payload["id"], {
            "payload": base64.b64encode(raw).decode("ascii"),
            "sig": base64.b64encode(self.signer.sign(raw)).decode("ascii"),
            "hub": payload["hub"],
        }

    def why_not(self, node: str, container: dict[str, Any] | None) -> str | None:
        """Why this container can't be updated from Ops now, or None."""
        return self.cannot_update(container) or self.can_send(node)

    def cannot_update(self, container: dict[str, Any] | None,
                      unmanaged: dict[str, Any] | None = None) -> str | None:
        """Why this container can't be updated from Ops at all (pinned by
        digest, or not managed by the deploy backend), as opposed to not
        right now (node offline, standby hub). `unmanaged` is the stored
        list, for callers that check many containers at once."""
        c = container or {}
        if "@sha256:" in str(c.get("image")):
            return DIGEST_REASON
        if unmanaged is None:
            unmanaged = self.unmanaged()
        known = unmanaged.get(c.get("key"))
        if (known and c.get("id") and known.get("id") == c.get("id")
                and time.time() - float(known.get("at") or 0) < UNMANAGED_TTL):
            return known.get("reason")
        return None

    def unmanaged(self) -> dict[str, Any]:
        """Containers the executors said they can't update, by key."""
        return self.state.db.get_setting(UNMANAGED_SETTING) or {}

    def forget_unmanaged(self) -> None:
        """Ask the executors again (Check now)."""
        self.state.db.set_setting(UNMANAGED_SETTING, {})
        self.asked.clear()

    @serialized
    def remember_unmanaged(self, node: str, name: str, result: dict[str, Any]) -> None:
        """Note a container the executor said it can't update, so the
        Updates page stops offering it."""
        if not is_unmanaged(result):
            return
        c = container_state(self.state, node, name)
        if c is None or not c.get("id"):
            return
        known = self.state.db.get_setting(UNMANAGED_SETTING) or {}
        known[_key(node, name)] = {"id": c["id"], "reason": str(result.get("error") or "")[:500], "at": time.time()}
        # Forget containers that no longer exist.
        live = {_key(n.name, x.get("name", "")) for n in self.state.db.list_nodes()
                for x in (n.snapshot or {}).get("containers") or []}
        self.state.db.set_setting(UNMANAGED_SETTING, {k: v for k, v in known.items() if k in live})

    def can_send(self, node: str) -> str | None:
        """Why a command can't go to this node now, or None."""
        if not self.state.writable:
            if self.state.settings.role == "primary":
                return "This hub is read-only after a takeover; updates run from the hub in control."
            return "This hub is a standby; updates run from the primary."
        row = next((n for n in self.state.db.list_nodes() if n.name == node), None)
        if node not in self.state.connections:
            if row and self.state.is_online(node, row.last_seen):
                # Reporting recently (to another hub, or between check-ins),
                # but commands need a live connection to this hub.
                return f"{self.state.db.node_label(node)}'s agent isn't connected to this hub right now; try again in a minute"
            return f"{self.state.db.node_label(node)} is offline; it can be updated once its agent is back"
        info = (row.agent_info if row else None) or {}
        if not info.get("executor"):
            return f"No executor on {self.state.db.node_label(node)}, so Ops can't update it (see the executor in the deploy guide)"
        return None

    async def send(self, node: str, command: str, container: str, action: str | None = None,
                   timeout: float = STEP_TIMEOUT, wake: dict[str, str] | None = None) -> dict[str, Any]:
        why = self.can_send(node)
        if why:
            raise CommandError(why)
        request, env = self.envelope(node, command, container, action, wake)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[request] = fut
        try:
            await self.state.connections[node].send_json({"type": "exec", "request": request, "envelope": env})
            result = await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            raise CommandError(f"{self.state.db.node_label(node)} didn't answer in time") from None
        except (KeyError, RuntimeError, ConnectionError) as exc:
            raise CommandError(f"lost the connection to {self.state.db.node_label(node)}: {type(exc).__name__}") from None
        finally:
            self.pending.pop(request, None)
        return result if isinstance(result, dict) else {"status": "failed", "error": "invalid answer"}

    def resolve(self, request: str, result: Any) -> None:
        fut = self.pending.get(request)
        if fut is not None and not fut.done():
            fut.set_result(result)


def container_state(state: Any, node: str, name: str) -> dict[str, Any] | None:
    for n in state.db.list_nodes():
        if n.name == node:
            for c in (n.snapshot or {}).get("containers") or []:
                if c.get("name") == name:
                    return c
    return None


def is_one_shot(c: dict[str, Any] | None) -> bool:
    """A container that has finished successfully (exit code 0)."""
    return bool(c) and c.get("state") == "exited" and str(c.get("status") or "").lower().startswith("exited (0)")


def setup(state: Any) -> None:
    """Create the command bus and job runner (primary and standby both get
    a key, so a standby is ready for a takeover; only a primary sends)."""
    key = load_signing_key(state.settings.data_dir / KEY_FILE)
    state.commands = CommandBus(state, key)
    from .jobs import Jobs

    state.jobs = Jobs(state, state.commands)
    stale = state.db.interrupt_jobs(keep_self_restart=True)
    if stale:
        log.warning("%d update job(s) were cut short by a restart", stale)
