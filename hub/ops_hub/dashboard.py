# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the dashboard view from cached data only, never from live agent
calls, so the first paint is fast even when a node is unreachable."""

from __future__ import annotations

import time
from typing import Any

from . import __version__
from .discovery import container_url, service_for
from .metrics import primary_temp, temp_max
from .state import HubState
from .themes import DEFAULT_THEME


def hub_info(state: HubState) -> dict[str, Any]:
    return {
        "name": state.settings.hub_name,
        "role": state.settings.role,
        "term": state.db.term,
        "writable": state.settings.writable,
        "version": __version__,
    }


def container_key(node: str, name: str) -> str:
    return f"container:{node}/{name}"


def node_key(node: str) -> str:
    return f"node:{node}"


def build_nodes(state: HubState, now: float | None = None, with_widgets: bool = True) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    configs = state.db.widget_configs() if with_widgets else {}
    cache = state.widgets.cache if with_widgets and state.widgets else {}
    nodes = []
    for row in state.db.list_nodes():
        snapshot = row.snapshot or {}
        agent = row.agent_info or {}
        address = row.address or agent.get("address") or None
        containers = []
        for c in snapshot.get("containers", []):
            service = service_for(c.get("image", ""), c.get("labels"))
            containers.append(
                {
                    **c,
                    "key": container_key(row.name, c.get("name", "")),
                    "service": (
                        {"id": service.id, "name": service.name, "category": service.category}
                        if service
                        else None
                    ),
                    "url": container_url(c, address, service),
                }
            )
            if with_widgets:
                containers[-1]["widget"] = widget_view(containers[-1], configs, cache)
        containers.sort(key=lambda c: c.get("name", ""))
        outages = state.db.list_outages(row.name, since=now - 7 * 86400, limit=50)
        hub_outages = [o for o in outages if o["source"] == "hub"]
        sensor = primary_temp(row)
        tmax, tmax_source = temp_max(row, sensor)
        nodes.append(
            {
                "name": row.name,
                "key": node_key(row.name),
                "online": state.is_online(row.name, row.last_seen, now),
                "last_seen": row.last_seen,
                "snapshot_at": row.snapshot_at,
                "address": address,
                "agent_version": agent.get("agent_version") or None,
                "host": snapshot.get("host"),
                "docker": snapshot.get("docker"),
                "containers": containers,
                "metrics": row.metrics,
                "metrics_at": row.metrics_at,
                "temp": (
                    {"label": sensor["label"], "value": sensor["value"], "max": tmax, "max_source": tmax_source}
                    if sensor
                    else None
                ),
                "prefs": row.prefs or {},
                "outages": {
                    "open": next((o for o in hub_outages if o["ended_at"] is None), None),
                    "count_7d": len(hub_outages),
                    "recent": outages[:5],
                },
            }
        )
    return nodes


def widget_view(container: dict[str, Any], configs: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    from .widgets import TYPES

    key = container["key"]
    service = (container.get("service") or {}).get("id")
    cfg = configs.get(key) or {}
    return {
        "type": service if service in TYPES else None,
        "configured": bool(cfg.get("secret")),  # never the credentials themselves
        "url": cfg.get("url"),
        "insecure_tls": bool(cfg.get("insecure_tls")),
        **(cache.get(key) or {"status": None}),
    }


def build_alerts(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Live problems for the header badge and the top of the Alerts page."""
    alerts = []
    for n in nodes:
        if not n["online"]:
            since = (n["outages"]["open"] or {}).get("started_at") or n["last_seen"]
            alerts.append({"kind": "offline", "severity": "critical", "node": n["name"], "since": since})
        t = n.get("temp")
        if n["online"] and t and t["value"] >= t["max"] * 0.95:
            alerts.append(
                {"kind": "hot", "severity": "warning", "node": n["name"], "value": t["value"], "max": t["max"]}
            )
    return alerts


def build_dashboard(state: HubState) -> dict[str, Any]:
    nodes = build_nodes(state)
    return {
        "hub": hub_info(state),
        "generated_at": time.time(),
        "nodes": nodes,
        "alerts": build_alerts(nodes),
        "layout": state.db.get_setting("layout") or {"version": 1, "groups": [], "hidden": [], "overrides": {}},
        "theme": state.db.get_setting("theme") or DEFAULT_THEME,
    }
