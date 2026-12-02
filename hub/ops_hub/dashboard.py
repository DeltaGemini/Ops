# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the dashboard view from cached data only, never from live agent
calls, so the first paint is fast even when a node is unreachable."""

from __future__ import annotations

import time
from typing import Any

from . import __version__
from .discovery import container_url, service_for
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


def build_nodes(state: HubState, now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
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
                    "url": container_url(c, address),
                }
            )
        containers.sort(key=lambda c: c.get("name", ""))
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
            }
        )
    return nodes


def build_dashboard(state: HubState) -> dict[str, Any]:
    return {
        "hub": hub_info(state),
        "generated_at": time.time(),
        "nodes": build_nodes(state),
        "layout": state.db.get_setting("layout") or {"version": 1, "groups": [], "hidden": [], "overrides": {}},
        "theme": state.db.get_setting("theme") or DEFAULT_THEME,
    }
