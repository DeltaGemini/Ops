# SPDX-License-Identifier: AGPL-3.0-or-later
"""The compact status summary and event stream for companion apps.

The summary is cheap enough for home-screen widgets to poll: per node
whether it's online, its temperature, CPU and memory, container counts and
updates waiting, plus the hub's role and term so a client can tell which
hub is in control. Everything comes from data the hub already holds; no
agent is asked.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

from . import audit
from .dashboard import build_alerts, build_nodes, hub_info, update_summary

EVENT_EVERY = 5.0  # seconds between checks for a changed summary
HEARTBEAT = 25.0  # seconds between keep-alive comments
MAX_STREAMS = 20


def _health(c: dict[str, Any]) -> str | None:
    status = str(c.get("status") or "")
    for word in ("unhealthy", "healthy", "health: starting"):
        if f"({word})" in status:
            return "starting" if word == "health: starting" else word
    return None


def summary(state: Any, containers: bool = False, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    nodes = build_nodes(state, now, with_widgets=False)
    hub = hub_info(state, detail=False)
    hub["in_control"] = state.writable
    alerts = build_alerts(nodes, hub_info(state))
    out_nodes = []
    for n in nodes:
        cs = n["containers"]
        metrics = n.get("metrics") or {}
        temp = n.get("temp")
        entry: dict[str, Any] = {
            "name": n["name"],
            "display_name": n["display_name"],
            "online": n["online"],
            "last_seen": n["last_seen"],
            "temp_c": round(temp["value"], 1) if temp else None,
            "temp_max_c": temp["max"] if temp else None,
            "cpu_percent": metrics.get("cpu"),
            "mem_percent": metrics.get("mem_percent"),
            "containers": {
                "total": len(cs),
                "running": sum(1 for c in cs if c.get("state") == "running"),
                "unhealthy": sum(1 for c in cs if _health(c) == "unhealthy"),
            },
            "updates": sum(1 for c in cs if (c.get("update") or {}).get("waiting")),
            "alerts": sum(1 for a in alerts if a.get("node") == n["name"]),
        }
        if containers:
            entry["container_list"] = [
                {"name": c.get("name"), "state": c.get("state"), "health": _health(c),
                 "update": bool((c.get("update") or {}).get("waiting"))}
                for c in cs
            ]
        out_nodes.append(entry)
    security = audit.summary(audit.findings(state, nodes))
    return {
        "hub": hub,
        "generated_at": now,
        "nodes": out_nodes,
        "alerts": len(alerts) + security["alerting"],
        "updates": update_summary(state, nodes)["waiting"],
        "security": security["by_severity"],
    }


def fingerprint(s: dict[str, Any]) -> str:
    """Changes when anything a client shows changes (not the timestamps)."""
    stable = {**s, "generated_at": None,
              "nodes": [{**n, "last_seen": None} for n in s["nodes"]]}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()[:16]


class Streams:
    def __init__(self) -> None:
        self.open = 0


async def events(state: Any, is_disconnected: Any, every: float = EVENT_EVERY, heartbeat: float = HEARTBEAT):
    """Server-Sent Events: a `summary` event at once and whenever it
    changes, and a comment line as a keep-alive."""
    last = None
    quiet = 0.0
    while True:
        if await is_disconnected():
            return
        s = await asyncio.to_thread(summary, state)
        fp = fingerprint(s)
        if fp != last:
            last, quiet = fp, 0.0
            yield f"event: summary\nid: {fp}\ndata: {json.dumps(s, separators=(',', ':'))}\n\n"
        elif quiet >= heartbeat:
            quiet = 0.0
            yield ": keep-alive\n\n"
        await asyncio.sleep(every)
        quiet += every
