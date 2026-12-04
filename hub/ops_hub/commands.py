# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signed commands to executors, and update jobs built from them.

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

from .security import load_or_create_secret

log = logging.getLogger("ops.commands")

KEY_FILE = "command-signing.key"
PREVIEW_TIMEOUT = 60.0
STEP_TIMEOUT = 31 * 60.0  # the executor allows 30 minutes per step
HEALTH_WAIT = 120.0
HEALTH_POLL = 5.0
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


# Ops's own images. Recreating them from Ops would cut the very connection
# (agent) or process (hub) the update runs through, so they are updated in
# the deploy backend instead.
SELF_IMAGES = ("ops-agent", "ops-hub")
SELF_REASON = "Ops can't update its own agent or hub; update it in your deploy backend"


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
        if container is not None and is_self_image(container.get("image")):
            return SELF_REASON
        return self.can_send(node)

    def can_send(self, node: str) -> str | None:
        """Why a command can't go to this node now, or None."""
        if not self.state.writable:
            if self.state.settings.role == "primary":
                return "This hub is read-only after a takeover; updates run from the hub in control."
            return "This hub is a standby; updates run from the primary."
        if node not in self.state.connections:
            return f"{node} is offline"
        info = next((n.agent_info for n in self.state.db.list_nodes() if n.name == node), None) or {}
        if not info.get("executor"):
            return f"No executor on {node}"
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
        except asyncio.TimeoutError:
            raise CommandError(f"{node} didn't answer in time") from None
        except (KeyError, RuntimeError, ConnectionError) as exc:
            raise CommandError(f"lost the connection to {node}: {type(exc).__name__}") from None
        finally:
            self.pending.pop(request, None)
        return result if isinstance(result, dict) else {"status": "failed", "error": "invalid answer"}

    def resolve(self, request: str, result: Any) -> None:
        fut = self.pending.get(request)
        if fut is not None and not fut.done():
            fut.set_result(result)


def _short(text: Any) -> str:
    s = str(text or "")
    return s if len(s) <= MAX_OUTPUT else s[-MAX_OUTPUT:]


def _step(command: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "command": command,
        "status": result.get("status", "failed"),
        "error": result.get("error"),
        "output": _short(result.get("output")),
        "image_before": result.get("image_before"),
        "image_after": result.get("image_after"),
        "no_rollback": bool(result.get("no_rollback")),
        "note": result.get("note"),
        "at": time.time(),
    }


def container_state(state: Any, node: str, name: str) -> dict[str, Any] | None:
    for n in state.db.list_nodes():
        if n.name == node:
            for c in (n.snapshot or {}).get("containers") or []:
                if c.get("name") == name:
                    return c
    return None


@dataclass
class Jobs:
    state: Any
    bus: CommandBus
    tasks: set = field(default_factory=set)

    async def preview(self, keys: list[str]) -> list[dict[str, Any]]:
        async def one(key: str) -> dict[str, Any]:
            parts = split_key(key)
            if parts is None:
                return {"key": key, "ok": False, "error": "not a container"}
            node, name = parts
            out: dict[str, Any] = {"key": key, "node": node, "container": name, "ok": False}
            try:
                for action in ("pull", "up"):
                    r = await self.bus.send(node, "preview", name, action, timeout=PREVIEW_TIMEOUT)
                    if r.get("status") != "done":
                        out["error"] = r.get("error") or "preview failed"
                        return out
                    out[action] = r.get("preview")
                    out["stack"], out["service"] = r.get("stack"), r.get("service")
                    if r.get("no_rollback"):
                        out["no_rollback"], out["note"] = True, r.get("note")
            except CommandError as exc:
                out["error"] = str(exc)
                return out
            out["ok"] = True
            return out

        # One node at a time per node (the executor runs one command at a
        # time anyway); nodes in parallel.
        by_node: dict[str, list[str]] = {}
        for k in keys:
            by_node.setdefault((split_key(k) or ("?", ""))[0], []).append(k)

        async def node_run(ks: list[str]) -> list[dict[str, Any]]:
            return [await one(k) for k in ks]

        results = await asyncio.gather(*(node_run(ks) for ks in by_node.values()))
        flat = {r["key"]: r for group in results for r in group}
        return [flat[k] for k in keys]

    def start(self, kind: str, keys: list[str], automatic: bool = False,
              skipped: dict[str, str] | None = None) -> dict[str, Any]:
        """Start a job in the background. `skipped` holds containers an
        automatic job leaves alone, with the reason, so the history says so."""
        skipped = skipped or {}
        job = {
            "id": uuid.uuid4().hex[:16],
            "kind": kind,  # update | rollback | start | stop | restart
            "automatic": automatic,
            "term": self.state.db.term,
            # Run by the standby while it was in control after a takeover.
            "takeover": self.state.settings.role == "standby",
            "hub": self.state.settings.hub_name,
            "created_at": time.time(),
            "finished_at": None,
            "status": "running",
            "items": [
                {"key": k, "node": (split_key(k) or ("", ""))[0], "container": (split_key(k) or ("", ""))[1],
                 "status": "skipped" if k in skipped else "waiting", "steps": [],
                 **({"note": skipped[k]} if k in skipped else {})}
                for k in keys
            ],
        }
        self.state.db.save_job(job)
        task = asyncio.get_running_loop().create_task(self._run(job))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    async def _run(self, job: dict[str, Any]) -> None:
        by_node: dict[str, list[dict[str, Any]]] = {}
        for item in job["items"]:
            by_node.setdefault(item["node"], []).append(item)

        async def node_run(items: list[dict[str, Any]]) -> None:
            for item in items:
                if item["status"] == "skipped":
                    continue
                try:
                    await self._item(job, item)
                except Exception:  # noqa: BLE001 - one item must not stop the rest
                    log.exception("update of %s failed unexpectedly", item["key"])
                    item["status"] = "failed"
                self.state.db.save_job(job)

        await asyncio.gather(*(node_run(items) for items in by_node.values()))
        statuses = {i["status"] for i in job["items"]} - {"skipped"}
        if not statuses:
            job["status"] = "skipped"
        elif statuses <= {"done", "unchanged"}:
            job["status"] = "done"
        else:
            job["status"] = "failed" if statuses <= {"failed", "refused"} else "partial"
        job["finished_at"] = time.time()
        self.state.db.save_job(job)
        log.info("%s job %s finished: %s", job["kind"], job["id"], job["status"])
        bad = [i for i in job["items"] if i["status"] not in ("done", "unchanged", "skipped")]
        if job.get("automatic") and self.state.notifier.configured:
            done = [i for i in job["items"] if i["status"] == "done"]
            if done:
                names = ", ".join(f"{i['container']} on {i['node']}" for i in done[:5])
                await self.state.notifier.send("Updated automatically", f"{names}.", priority="low", tags=["package"])
        if bad and self.state.notifier.configured:
            names = ", ".join(f"{i['container']} on {i['node']}" for i in bad[:5])
            what = {"update": "Update", "rollback": "Rollback", "start": "Start", "stop": "Stop",
                    "restart": "Restart"}.get(job["kind"], "Job")
            await self.state.notifier.send(
                f"{what} needs attention",
                f"{names}: see the Updates page.",
                priority="high",
                tags=["warning"],
            )

    async def _item(self, job: dict[str, Any], item: dict[str, Any]) -> None:
        node, name = item["node"], item["container"]
        item["status"] = "running"
        self.state.db.save_job(job)
        if job["kind"] in CONTROL_KINDS:
            commands = [f"{job['kind']}_container"]
        elif job["kind"] == "update":
            commands = ["pull_image", "redeploy_stack"]
        else:
            commands = ["rollback"]
        one_shot = is_one_shot(container_state(self.state, node, name))
        for command in commands:
            try:
                result = await self.bus.send(node, command, name)
            except CommandError as exc:
                result = {"status": "failed", "error": str(exc)}
            item["steps"].append(_step(command, result))
            self.state.db.save_job(job)
            if result.get("status") != "done":
                item["status"] = result.get("status", "failed") if result.get("status") == "refused" else "failed"
                return
        if job["kind"] == "stop":
            stopped, detail = await self._stopped(node, name)
            item["steps"].append({"command": "stopped", "status": "done" if stopped else "failed", "error": detail,
                                  "at": time.time()})
            item["status"] = "done" if stopped else "failed"
            return
        healthy, detail = await self._health(node, name, one_shot)
        item["steps"].append({"command": "health", "status": "done" if healthy else "failed", "error": detail,
                              "at": time.time()})
        pull = next((s for s in item["steps"] if s["command"] == "pull_image"), None)
        changed = pull is not None and pull.get("image_before") != pull.get("image_after")
        item["status"] = ("done" if changed or job["kind"] != "update" else "unchanged") if healthy else "unhealthy"

    async def _stopped(self, node: str, name: str) -> tuple[bool, str | None]:
        """Wait until the agent reports the container no longer running."""
        deadline = time.monotonic() + HEALTH_WAIT
        seen = None
        while time.monotonic() < deadline:
            seen = container_state(self.state, node, name)
            if seen is None or seen.get("state") not in ("running", "restarting"):
                return True, None
            await asyncio.sleep(HEALTH_POLL)
        return False, f"{name} is still {seen.get('state') if seen else 'unknown'}"

    async def _health(self, node: str, name: str, one_shot: bool = False) -> tuple[bool, str | None]:
        """Wait until the agent reports the container running and not
        unhealthy. Containers with a health check get the time it needs. A
        one-shot container (one that had finished with exit code 0 before,
        such as a helper that copies files and exits) is healthy once it
        has finished with exit code 0 again."""
        deadline = time.monotonic() + HEALTH_WAIT
        seen = None
        while time.monotonic() < deadline:
            c = container_state(self.state, node, name)
            if c is not None:
                seen = c
                status = str(c.get("status") or "").lower()
                if c.get("state") == "running" and "unhealthy" not in status and "starting" not in status:
                    return True, None
                if one_shot and is_one_shot(c):
                    return True, None
            await asyncio.sleep(HEALTH_POLL)
        if seen is None:
            return False, f"{name} hasn't reappeared on {node}"
        return False, f"{name} is {seen.get('state')} ({seen.get('status')})"


def is_one_shot(c: dict[str, Any] | None) -> bool:
    """A container that has finished successfully (exit code 0)."""
    return bool(c) and c.get("state") == "exited" and str(c.get("status") or "").lower().startswith("exited (0)")


def setup(state: Any) -> None:
    """Create the command bus and job runner (primary and standby both get
    a key, so a standby is ready for a takeover; only a primary sends)."""
    key = load_signing_key(state.settings.data_dir / KEY_FILE)
    state.commands = CommandBus(state, key)
    state.jobs = Jobs(state, state.commands)
    stale = state.db.interrupt_jobs()
    if stale:
        log.warning("%d update job(s) were cut short by a restart", stale)
