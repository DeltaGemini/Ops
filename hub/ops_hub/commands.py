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
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .security import load_or_create_secret
from .stacks import modes as stack_modes
from .stacks import project_of, start_order, together
from .db import serialized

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
# How often the hub asks executors (read-only previews) whether containers
# with an update can be updated at all.
PROBE_EVERY = 900.0


def _key(node: str, name: str) -> str:
    return f"container:{node}/{name}"


def is_unmanaged(result: dict[str, Any]) -> bool:
    if result.get("status") != "refused":
        return False
    return bool(result.get("unmanaged")) or any(t in str(result.get("error")) for t in _UNMANAGED_TEXT)


# How long the hub waits for its own agent or hub to come back on the new
# image (the executor waits 3 minutes before it rolls back).
SELF_WAIT = 300.0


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

    def cannot_update(self, container: dict[str, Any] | None) -> str | None:
        """Why this container can't be updated from Ops at all (pinned by
        digest, or not managed by the deploy backend), as opposed to not
        right now (node offline, standby hub)."""
        c = container or {}
        if "@sha256:" in str(c.get("image")):
            return DIGEST_REASON
        known = (self.state.db.get_setting(UNMANAGED_SETTING) or {}).get(c.get("key"))
        if (known and c.get("id") and known.get("id") == c.get("id")
                and time.time() - float(known.get("at") or 0) < UNMANAGED_TTL):
            return known.get("reason")
        return None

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
        if node not in self.state.connections:
            return f"{node} is offline; it can be updated once its agent is back"
        info = next((n.agent_info for n in self.state.db.list_nodes() if n.name == node), None) or {}
        if not info.get("executor"):
            return f"No executor on {node}, so Ops can't update it (see the executor in the deploy guide)"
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
            if is_self_image((container_state(self.state, node, name) or {}).get("image")):
                out["self_update"] = True
            try:
                for action in ("pull", "up"):
                    r = await self.bus.send(node, "preview", name, action, timeout=PREVIEW_TIMEOUT)
                    self.bus.remember_unmanaged(node, name, r)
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
        # Ops's own containers go last: agents last on each node, then hubs
        # one at a time, this hub's own container at the very end (the
        # update restarts the process running this job).
        hubs = [i for i in job["items"] if self._is_hub(i)]
        hubs.sort(key=lambda i: self._is_this_hub(i))
        by_node: dict[str, list[dict[str, Any]]] = {}
        for item in job["items"]:
            if item not in hubs:
                by_node.setdefault(item["node"], []).append(item)
        for items in by_node.values():
            items.sort(key=lambda i: self._is_self(i))

        async def node_run(items: list[dict[str, Any]]) -> None:
            for unit in self._units(job, items):
                try:
                    if len(unit) > 1:
                        await self._group(job, unit)
                    elif unit[0]["status"] != "skipped":
                        await self._item(job, unit[0])
                except Exception:  # noqa: BLE001 - one item must not stop the rest
                    log.exception("update of %s failed unexpectedly", ", ".join(i["key"] for i in unit))
                    for i in unit:
                        if i["status"] in ("waiting", "running", "checking"):
                            i["status"] = "failed"
                self.state.db.save_job(job)

        await asyncio.gather(*(node_run(items) for items in by_node.values()))
        await node_run(hubs)
        await self._finish(job)

    def _units(self, job: dict[str, Any], items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        """One node's items as the units an update runs: containers of one
        stack (updating together) as a group, at the first one's place;
        everything else, and Ops's own containers, one at a time."""
        if job["kind"] != "update":
            return [[i] for i in items]
        modes = stack_modes(self.state.db)
        units: list[list[dict[str, Any]]] = []
        groups: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            project = None if self._is_self(item) else project_of(
                container_state(self.state, item["node"], item["container"]))
            if project and together(modes, item["node"], project):
                if project not in groups:
                    groups[project] = []
                    units.append(groups[project])
                groups[project].append(item)
            else:
                units.append([item])
        return units

    async def _send_step(self, job: dict[str, Any], item: dict[str, Any], command: str) -> bool:
        """Send one command for an item and record it; False when it didn't
        succeed (the item's status then says why)."""
        node, name = item["node"], item["container"]
        try:
            result = await self.bus.send(node, command, name)
        except CommandError as exc:
            result = {"status": "failed", "error": str(exc)}
        item["steps"].append(_step(command, result))
        self.state.db.save_job(job)
        self.bus.remember_unmanaged(node, name, result)
        if result.get("status") != "done":
            item["status"] = "refused" if result.get("status") == "refused" else "failed"
            return False
        return True

    @staticmethod
    def _changed(item: dict[str, Any]) -> dict[str, Any] | None:
        """The item's pull step when it brought a new image."""
        pull = next((s for s in item["steps"] if s["command"] == "pull_image" and s["status"] == "done"), None)
        if pull and pull.get("image_before") != pull.get("image_after"):
            return pull
        return None

    async def _group(self, job: dict[str, Any], items: list[dict[str, Any]]) -> None:
        """Update one stack's containers together (see the module notes)."""
        containers = {id(i): container_state(self.state, i["node"], i["container"]) for i in items}
        project = project_of(containers[id(items[0])]) or "?"
        skipped = [i for i in items if i["status"] == "skipped"]
        if skipped:
            names = ", ".join(i["container"] for i in skipped)
            for i in items:
                if i["status"] != "skipped":
                    i["status"] = "skipped"
                    i["note"] = f"Skipped with the rest of stack {project}: {names} couldn't be updated this time."
            return
        one_shot = {id(i): is_one_shot(containers[id(i)]) for i in items}
        for i in items:
            i["status"], i["group"] = "running", project
        self.state.db.save_job(job)

        # 1. Pull every image before anything restarts.
        for i in items:
            if not await self._send_step(job, i, "pull_image"):
                for other in items:
                    if other["status"] == "running":
                        other["status"] = "skipped"
                        other["note"] = (f"Not restarted: {i['container']} couldn't be pulled, so stack {project} "
                                         "was left as it was.")
                return

        # 2. Redeploy in the stack's start order, 3. check them together.
        bad: list[dict[str, Any]] = []
        for i in start_order([(i, containers[id(i)]) for i in items]):
            if not await self._send_step(job, i, "redeploy_stack"):
                bad.append(i)
                break
        if not bad:
            for i in items:
                i["status"] = "checking"
            self.state.db.save_job(job)
            checks = await asyncio.gather(*(self._health(i["node"], i["container"], one_shot[id(i)]) for i in items))
            for i, (healthy, detail) in zip(items, checks):
                i["steps"].append({"command": "health", "status": "done" if healthy else "failed", "error": detail,
                                   "at": time.time()})
                i["status"] = ("done" if self._changed(i) else "unchanged") if healthy else "unhealthy"
                if not healthy:
                    bad.append(i)
            self.state.db.save_job(job)
        if not bad:
            return

        # 4. Something failed: put every changed member back.
        names = ", ".join(i["container"] for i in bad)
        for i in items:
            if i not in bad:
                i["status"] = "rolled_back"
                i["note"] = f"Put back on its previous image with the rest of stack {project}, because {names} failed."
            if self._changed(i) is None:
                continue
            if self._changed(i).get("no_rollback"):
                i["note"] = (f"Stack {project} was rolled back because {names} failed, but this container has no "
                             "rollback copy (Docker no longer had its previous image); check it.")
                if i not in bad:
                    i["status"] = "failed"
                continue
            was = i["status"]
            ok = await self._send_step(job, i, "rollback")
            if i in bad:
                i["status"] = was
                i["note"] = (f"Stack {project} was put back on its previous images." if ok
                             else "Rolling it back failed too; check it.")
            elif not ok:
                i["note"] = f"Stack {project} was being rolled back because {names} failed, but this rollback failed."
        self.state.db.save_job(job)

    def _image(self, item: dict[str, Any]) -> str | None:
        return (container_state(self.state, item["node"], item["container"]) or {}).get("image")

    def _is_self(self, item: dict[str, Any]) -> bool:
        return is_self_image(self._image(item))

    def _is_hub(self, item: dict[str, Any]) -> bool:
        return self._is_self(item) and "ops-hub" in str(self._image(item)).split("@", 1)[0].rsplit("/", 1)[-1]

    def _is_this_hub(self, item: dict[str, Any]) -> bool:
        """Whether this item is the container this hub runs in (Docker sets
        a container's hostname to the start of its ID)."""
        c = container_state(self.state, item["node"], item["container"]) or {}
        host = socket.gethostname()
        return bool(c.get("id")) and len(host) >= 12 and str(c["id"]).startswith(host)

    async def _finish(self, job: dict[str, Any]) -> None:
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
        if job["kind"] == "update" and self._is_self(item):
            await self._self_item(job, item)
            return
        if job["kind"] in CONTROL_KINDS:
            commands = [f"{job['kind']}_container"]
        elif job["kind"] == "update":
            commands = ["pull_image", "redeploy_stack"]
        else:
            commands = ["rollback"]
        one_shot = is_one_shot(container_state(self.state, node, name))
        for command in commands:
            if not await self._send_step(job, item, command):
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

    async def _self_item(self, job: dict[str, Any], item: dict[str, Any]) -> None:
        """Update one of Ops's own containers with self_update."""
        node, name = item["node"], item["container"]
        this_hub = self._is_this_hub(item)
        try:
            result = await self.bus.send(node, "self_update", name)
        except CommandError as exc:
            result = {"status": "failed", "error": str(exc)}
        if result.get("status") == "refused" and "not allowed" in str(result.get("error")):
            result["error"] = SELF_OLD_EXECUTOR
        step = _step("self_update", result)
        item["steps"].append(step)
        if result.get("status") != "done":
            item["status"] = "refused" if result.get("status") == "refused" else "failed"
            return
        before, after = step.get("image_before"), step.get("image_after")
        if not after or after == before:
            item["status"] = "unchanged"
            return
        item["status"], item["want_image"] = "checking", after
        if this_hub:
            # This process is about to be replaced; the next one finishes
            # the job (see resume).
            item["self_restart"] = True
        self.state.db.save_job(job)
        await self._self_check(job, item, time.monotonic() + SELF_WAIT)

    async def _self_check(self, job: dict[str, Any], item: dict[str, Any], deadline: float) -> None:
        """Wait for one of Ops's own containers to run the new image."""
        node, name, want = item["node"], item["container"], item.get("want_image")
        before = next((s.get("image_before") for s in item["steps"] if s["command"] == "self_update"), None)
        seen = None
        while time.monotonic() < deadline:
            c = container_state(self.state, node, name)
            if c is not None and node in self.state.connections:
                seen = c
                status = str(c.get("status") or "").lower()
                if (c.get("image_id") == want and c.get("state") == "running"
                        and "unhealthy" not in status and "starting" not in status):
                    item["steps"].append({"command": "health", "status": "done", "error": None, "at": time.time()})
                    item["status"] = "done"
                    return
            await asyncio.sleep(HEALTH_POLL)
        if seen is not None and seen.get("image_id") == before and seen.get("state") == "running":
            detail = f"the new image didn't start, so the executor put {name} back on the previous one"
        elif seen is None:
            detail = f"{name} hasn't reported back from {node}"
        else:
            detail = f"{name} is {seen.get('state')} ({seen.get('status')})"
        item["steps"].append({"command": "health", "status": "failed", "error": detail, "at": time.time()})
        item["status"] = "unhealthy"

    async def probe(self) -> None:
        """Every so often, ask the executors (a read-only preview) whether
        each container with an update can be updated at all, once per
        container, so the Updates page only offers ones that can."""
        from .dashboard import build_nodes

        asked = self.bus.asked
        while True:
            await asyncio.sleep(60)
            try:
                for n in build_nodes(self.state, with_widgets=False):
                    for c in n["containers"]:
                        if (c.get("update") or {}).get("status") != "update" or not c.get("id"):
                            continue
                        seen = asked.get(c["key"])
                        if (seen and seen[0] == c["id"] and time.time() - seen[1] < UNMANAGED_TTL) \
                                or self.bus.why_not(n["name"], c):
                            continue
                        try:
                            r = await self.bus.send(n["name"], "preview", c["name"], "pull", timeout=PREVIEW_TIMEOUT)
                        except CommandError:
                            continue
                        asked[c["key"]] = (c["id"], time.time())
                        self.bus.remember_unmanaged(n["name"], c["name"], r)
            except Exception:  # noqa: BLE001 - keep probing later
                log.exception("checking which containers can be updated failed")
            await asyncio.sleep(PROBE_EVERY)

    async def resume(self) -> None:
        """Finish jobs whose last step restarted this hub: wait for its own
        container to report the new image, then close the job."""
        for job in self.state.db.list_jobs(limit=20):
            if job.get("status") != "running":
                continue
            item = next((i for i in job["items"] if i.get("self_restart") and i.get("status") == "checking"), None)
            if item is None:
                continue
            item.pop("self_restart", None)
            log.info("finishing update job %s after this hub's restart", job["id"])
            await self._self_check(job, item, time.monotonic() + SELF_WAIT)
            self.state.db.save_job(job)
            await self._finish(job)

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
    stale = state.db.interrupt_jobs(keep_self_restart=True)
    if stale:
        log.warning("%d update job(s) were cut short by a restart", stale)
