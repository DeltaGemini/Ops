# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only questions the hub asks agents only when someone wants the answer.

- **Image cleanup report:** each node's image list, read through the
  agent's GET-only socket proxy, compared with the containers the node
  reports. Images no container uses (stopped ones count as users) are
  listed with the space removing them would free. Ops only reports; it
  never removes an image. The lists are kept in memory, not in the
  database, and read again when the report is opened.
- **Log tail:** the last lines of one container's log, read when someone
  asks and passed straight back. Never stored, never written to the hub's
  log. The node's owner has to turn it on in the agent
  (`OPS_CONTAINER_LOGS=on`), because logs can hold secrets.

Both work on a standby hub too: they change nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

log = logging.getLogger("ops.ondemand")

IMAGES_TIMEOUT = 20.0
LOGS_TIMEOUT = 20.0
# A report opened twice in a row reuses lists read this recently.
IMAGES_FRESH = 30.0
ROLLBACK_PREFIX = "ops-rollback/"
DEFAULT_LINES = 200
MAX_LINES = 1000


class ReadError(Exception):
    """A question could not be put to a node (offline, too old, turned off)."""


def short_id(image_id: str) -> str:
    return image_id.removeprefix("sha256:")[:12]


def unique_size(image: dict[str, Any]) -> int:
    """What removing this image alone would free: its size less what it
    shares with other images, when the daemon said."""
    size = int(image.get("size") or 0)
    shared = int(image.get("shared_size") if image.get("shared_size") is not None else -1)
    return max(size - shared, 0) if shared >= 0 else size


def classify(images: list[dict[str, Any]], containers: list[dict[str, Any]]) -> dict[str, Any]:
    """Split a node's images into in use, rollback copies kept by Ops, and
    unused (tagged or dangling)."""
    used = {str(c.get("image_id") or "") for c in containers} - {""}
    unused: list[dict[str, Any]] = []
    rollback: list[dict[str, Any]] = []
    in_use = 0
    for im in images:
        if im["id"] in used:
            in_use += 1
            continue
        tags = list(im.get("tags") or [])
        entry = {
            "id": short_id(im["id"]),
            "tags": tags,
            "created": im.get("created") or 0,
            "size": int(im.get("size") or 0),
            "unique_size": unique_size(im),
            "shared_known": im.get("shared_size", -1) >= 0,
        }
        kept = [t for t in tags if t.startswith(ROLLBACK_PREFIX)]
        if kept:
            entry["container"] = kept[0].removeprefix(ROLLBACK_PREFIX).rsplit(":", 1)[0]
            rollback.append(entry)
        else:
            entry["kind"] = "unused" if tags else "dangling"
            unused.append(entry)
    unused.sort(key=lambda e: (-e["unique_size"], e["id"]))
    rollback.sort(key=lambda e: e.get("container") or "")
    return {
        "in_use": in_use,
        "unused": unused,
        "rollback": rollback,
        "dangling": sum(1 for e in unused if e["kind"] == "dangling"),
        # Removing every unused image frees at least the sum of what each
        # holds alone, and at most the sum of their sizes (layers they
        # share only with each other go too).
        "reclaim_min": sum(e["unique_size"] for e in unused),
        "reclaim_max": sum(e["size"] for e in unused),
        "sizes_exact": all(e["shared_known"] for e in unused),
    }


class Reads:
    """Questions to agents and the answers on their way back."""

    def __init__(self, state: Any):
        self.state = state
        # request id → (node asked, future for its answer)
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}
        # node → {"list": image list as the agent sent it, "received_at": …}
        self.images: dict[str, dict[str, Any]] = {}
        self.refreshed_at = 0.0
        self._refresh: asyncio.Task | None = None

    # --- asking ---------------------------------------------------------

    def capable(self, node: str, what: str) -> bool:
        row = self.state.db.get_node(node)
        return bool(row and (row.agent_info or {}).get(what))

    async def ask(self, node: str, kind: str, timeout: float, **fields: Any) -> dict[str, Any]:
        ws = self.state.connections.get(node)
        if ws is None:
            raise ReadError(f"{self.state.db.node_label(node)}'s agent isn't connected to this hub right now")
        request = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[request] = (node, fut)
        try:
            await ws.send_json({"type": kind, "request": request, **fields})
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            raise ReadError(f"{self.state.db.node_label(node)} didn't answer in time") from None
        except (RuntimeError, ConnectionError) as exc:
            raise ReadError(f"lost the connection to {self.state.db.node_label(node)}: {type(exc).__name__}") from None
        finally:
            self.pending.pop(request, None)

    def resolve(self, node: str, request: str, result: Any) -> None:
        """An answer from `node`; one meant for another node is ignored."""
        entry = self.pending.get(request)
        if entry is None or entry[0] != node:
            return
        fut = entry[1]
        if not fut.done():
            fut.set_result(result.model_dump() if hasattr(result, "model_dump") else result)

    # --- image cleanup report -------------------------------------------

    async def refresh_images(self, force: bool = False) -> None:
        """Ask every connected agent that can for its image list. Callers
        arriving while a refresh runs wait for that one."""
        if self._refresh is not None and not self._refresh.done():
            await asyncio.shield(self._refresh)
            return
        if not force and time.time() - self.refreshed_at < IMAGES_FRESH:
            return
        self._refresh = asyncio.ensure_future(self._read_all())
        await asyncio.shield(self._refresh)

    async def _read_all(self) -> None:
        nodes = [n for n in list(self.state.connections) if self.capable(n, "images")]

        async def one(node: str) -> None:
            try:
                answer = await self.ask(node, "images", IMAGES_TIMEOUT)
            except ReadError as exc:
                log.info("couldn't read %s's image list: %s", node, exc)
                return
            self.images[node] = {"list": answer, "received_at": time.time()}

        await asyncio.gather(*(one(n) for n in nodes))
        self.refreshed_at = time.time()

    def image_report(self) -> dict[str, Any]:
        """Every node's unused images, from the lists read last; offline
        nodes keep their last list, marked by when it was read."""
        known = set()
        nodes = []
        for row in self.state.db.list_nodes():
            known.add(row.name)
            agent = row.agent_info or {}
            entry: dict[str, Any] = {
                "node": row.name,
                "online": self.state.is_online(row.name, row.last_seen),
                "connected": row.name in self.state.connections,
                "supported": bool(agent.get("images")),
                "read_at": None,
                "error": None,
            }
            got = self.images.get(row.name)
            if got is not None:
                lst = got["list"]
                entry["read_at"] = lst.get("read_at") or got["received_at"]
                entry["error"] = lst.get("error") or None
                images = lst.get("images") or []
                snapshot = row.snapshot
                if snapshot is None:
                    entry["error"] = entry["error"] or "No container list from this node yet"
                elif images or not entry["error"]:
                    entry["total"] = len(images)
                    entry.update(classify(images, snapshot.get("containers") or []))
            nodes.append(entry)
        for gone in set(self.images) - known:
            del self.images[gone]
        return {"nodes": nodes, "refreshed_at": self.refreshed_at or None}

    # --- log tail ---------------------------------------------------------

    async def tail(self, node: str, container: str, lines: int = DEFAULT_LINES) -> dict[str, Any]:
        row = self.state.db.get_node(node)
        if row is None:
            raise LookupError("No such node")
        names = {c.get("name") for c in (row.snapshot or {}).get("containers") or []}
        if container not in names:
            raise LookupError("No such container on this node")
        if not (row.agent_info or {}).get("images"):
            raise ReadError(f"{self.state.db.node_label(node)}'s agent is too old to read logs; update it to 0.43 or later")
        if not (row.agent_info or {}).get("logs"):
            raise ReadError(f"Reading logs is off on {self.state.db.node_label(node)}. Its owner can turn it on with "
                            "OPS_CONTAINER_LOGS=on in the agent's settings.")
        lines = min(max(int(lines), 1), MAX_LINES)
        answer = await self.ask(node, "logs", LOGS_TIMEOUT, container=container, lines=lines)
        if answer.get("error"):
            raise ReadError(str(answer["error"]))
        return {
            "node": node,
            "container": container,
            "lines": answer.get("lines") or [],
            "truncated": bool(answer.get("truncated")),
            "read_at": time.time(),
        }
