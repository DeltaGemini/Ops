# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update jobs: previews, pulls, redeploys, health checks and rollbacks,
built from the signed commands in ops_hub.commands (see that module for
how a stack updates as a group and how Ops updates itself)."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .commands import (
    CONTROL_KINDS,
    MAX_OUTPUT,
    PREVIEW_TIMEOUT,
    SELF_OLD_EXECUTOR,
    UNMANAGED_TTL,
    CommandBus,
    CommandError,
    container_state,
    is_one_shot,
    is_self_image,
    split_key,
)
from .stacks import modes as stack_modes
from .stacks import project_of, start_order, together
from .updates import node_arch, record_pulled

log = logging.getLogger("ops.jobs")

HEALTH_WAIT = 120.0
HEALTH_POLL = 5.0
# After an update, a container without a health check of its own has to keep
# running this long before it counts as healthy: one that crashes at start
# is "running" for a moment too.
STABLE_FOR = 30.0
# How long the hub waits for its own agent or hub to come back on the new
# image (the executor waits 3 minutes before it rolls back).
SELF_WAIT = 300.0
# How often the hub asks executors (read-only previews) whether containers
# with an update can be updated at all.
PROBE_EVERY = 900.0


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
        # Containers sharing this one's network that the executor recreated
        # or restarted with it (executors 0.30 and later).
        "followers": [str(f) for f in result.get("followers") or []][:20],
        "at": time.time(),
    }


@dataclass
class Jobs:
    state: Any
    bus: CommandBus
    tasks: set = field(default_factory=set)
    # True while automatic updates are being chosen (policies.run_automatic).
    choosing: bool = False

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
                    if r.get("followers"):
                        out["followers"] = [str(f) for f in r["followers"]][:20]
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
              skipped: dict[str, str] | None = None, stop_on_failure: bool = False,
              reasons: dict[str, str] | None = None) -> dict[str, Any]:
        """Start a job in the background. `skipped` holds containers an
        automatic job leaves alone, with the reason, so the history says so;
        `reasons` why it updates the others now."""
        skipped, reasons = skipped or {}, reasons or {}
        job = {
            "id": uuid.uuid4().hex[:16],
            "kind": kind,  # update | rollback | start | stop | restart
            "automatic": automatic,
            "stop_on_failure": stop_on_failure,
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
                 **({"note": skipped[k]} if k in skipped else {"why": reasons[k]} if k in reasons else {})}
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

        stopped: list[str] = []  # the item that failed, once one has

        async def node_run(items: list[dict[str, Any]]) -> None:
            for unit in self._units(job, items):
                if stopped:
                    for i in unit:
                        if i["status"] == "waiting":
                            i["status"] = "skipped"
                            i["note"] = f"Not started: the update of {stopped[0]} failed first."
                    continue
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
                if job.get("stop_on_failure") and not stopped:
                    bad = next((i for i in unit if i["status"] not in ("done", "unchanged", "skipped")), None)
                    if bad is not None:
                        stopped.append(f"{bad['container']} on {self.state.db.node_label(bad['node'])}")
                self.state.db.save_job(job)

        if job.get("stop_on_failure"):
            # One node after another, so a failure stops the rest.
            for items in by_node.values():
                await node_run(items)
        else:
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
        if command == "pull_image" and result.get("status") == "done":
            self._note_pulled(node, name, result)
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
            checks = await asyncio.gather(*(self._health_all(i, one_shot[id(i)], STABLE_FOR) for i in items))
            for i, (healthy, detail) in zip(items, checks, strict=False):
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

    def _note_pulled(self, node: str, name: str, result: dict[str, Any]) -> None:
        """Tell the update results what the tag points to now (see
        updates.record_pulled): the image just pulled, or, when nothing
        new came, the one the container already runs."""
        image_id = result.get("image_after") or result.get("image_before")
        c = container_state(self.state, node, name) or {}
        row = self.state.db.get_node(node)
        if not image_id or not c.get("image") or row is None:
            return
        try:
            record_pulled(self.state.db, str(c["image"]), node_arch(row.snapshot), str(image_id))
        except Exception:  # noqa: BLE001 - never fail a job over this bookkeeping
            log.exception("couldn't record the pulled image of %s on %s", name, node)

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
                names = ", ".join(f"{i['container']} on {self.state.db.node_label(i['node'])}" for i in done[:5])
                await self.state.notifier.send("Updated automatically", f"{names}.", priority="low", tags=["package"],
                                               kind="auto_update")
        if bad and self.state.notifier.configured:
            names = ", ".join(f"{i['container']} on {self.state.db.node_label(i['node'])}" for i in bad[:5])
            what = {"update": "Update", "rollback": "Rollback", "start": "Start", "stop": "Stop",
                    "restart": "Restart"}.get(job["kind"], "Job")
            await self.state.notifier.send(
                f"{what} needs attention",
                f"{names}: see the Updates page.",
                priority="high",
                tags=["warning"],
                kind="job_failed",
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
                if command == "redeploy_stack":
                    await self._put_back(job, item)
                return
        if job["kind"] == "stop":
            stopped, detail = await self._stopped(node, name)
            item["steps"].append({"command": "stopped", "status": "done" if stopped else "failed", "error": detail,
                                  "at": time.time()})
            item["status"] = "done" if stopped else "failed"
            return
        healthy, detail = await self._health_all(item, one_shot, STABLE_FOR if job["kind"] == "update" else 0.0)
        item["steps"].append({"command": "health", "status": "done" if healthy else "failed", "error": detail,
                              "at": time.time()})
        pull = next((s for s in item["steps"] if s["command"] == "pull_image"), None)
        changed = pull is not None and pull.get("image_before") != pull.get("image_after")
        item["status"] = ("done" if changed or job["kind"] != "update" else "unchanged") if healthy else "unhealthy"
        if not healthy and job["kind"] == "update":
            await self._put_back(job, item)

    async def _put_back(self, job: dict[str, Any], item: dict[str, Any]) -> None:
        """Roll back a container updated on its own whose update failed. Its
        status keeps saying what went wrong; the note says what was done."""
        pull = self._changed(item)
        if pull is None:
            return  # nothing new was installed, so there is nothing to undo
        if pull.get("no_rollback"):
            item["note"] = "It couldn't be rolled back: Docker no longer had its previous image. Check it."
            return
        was = item["status"]
        ok = await self._send_step(job, item, "rollback")
        item["status"] = was
        item["note"] = ("It was put back on its previous image." if ok else "Rolling it back failed too; check it.")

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
        self._note_pulled(node, name, result)
        before, after = step.get("image_before"), step.get("image_after")
        if not after or after == before:
            item["status"] = "unchanged"
            item["note"] = (f"{name} already runs the newest image; the last update check was older than it. "
                            "It no longer counts as waiting.")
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
            c = await asyncio.to_thread(container_state, self.state, node, name)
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
            detail = f"{name} hasn't reported back from {self.state.db.node_label(node)}"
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
            seen = await asyncio.to_thread(container_state, self.state, node, name)
            if seen is None or seen.get("state") not in ("running", "restarting"):
                return True, None
            await asyncio.sleep(HEALTH_POLL)
        return False, f"{name} is still {seen.get('state') if seen else 'unknown'}"

    async def _health_all(self, item: dict[str, Any], one_shot: bool = False,
                          stable: float = 0.0) -> tuple[bool, str | None]:
        """The item's health check, and that of the containers sharing its
        network that were recreated or restarted with it: a VPN container's
        clients count as part of its update."""
        node = item["node"]
        followers = next((s.get("followers") for s in reversed(item["steps"]) if s.get("followers")), None) or []
        checks = await asyncio.gather(self._health(node, item["container"], one_shot, stable),
                                      *(self._health(node, f, False, stable) for f in followers))
        healthy = all(ok for ok, _ in checks)
        detail = "; ".join(d for _, d in checks if d) or None
        return healthy, detail

    async def _health(self, node: str, name: str, one_shot: bool = False,
                      stable: float = 0.0) -> tuple[bool, str | None]:
        """Wait until the agent reports the container running and not
        unhealthy. Containers with a health check get the time it needs. A
        one-shot container (one that had finished with exit code 0 before,
        such as a helper that copies files and exits) is healthy once it
        has finished with exit code 0 again. With `stable`, one without a
        health check must be seen running for that many seconds in a row."""
        deadline = time.monotonic() + HEALTH_WAIT
        seen = None
        since: float | None = None
        while time.monotonic() < deadline:
            c = await asyncio.to_thread(container_state, self.state, node, name)
            if c is not None:
                seen = c
                status = str(c.get("status") or "").lower()
                if c.get("state") == "running" and "unhealthy" not in status and "starting" not in status:
                    since = time.monotonic() if since is None else since
                    if "(healthy)" in status or time.monotonic() - since >= stable:
                        return True, None
                else:
                    since = None
                if one_shot and is_one_shot(c):
                    return True, None
            await asyncio.sleep(HEALTH_POLL)
        if seen is None:
            return False, f"{name} hasn't reappeared on {self.state.db.node_label(node)}"
        return False, f"{name} is {seen.get('state')} ({seen.get('status')})"
