# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the dashboard view from cached data only, never from live agent
calls, so the first paint is fast even when a node is unreachable."""

from __future__ import annotations

import time
from typing import Any

from . import __version__, audit, background
from .containerwatch import live_problems
from .control import status as control_status
from .discovery import container_url, image_repository, service_for
from .diskwatch import live_disks
from .icons import container_icon, node_icon
from .metrics import primary_temp, temp_max
from .monitor import snoozed_until
from .replication import peer_timeout
from .state import HubState
from .themes import DEFAULT_THEME
from .updates import SETTING as UPDATES_SETTING
from .updates import WAITING, container_update, node_arch


def peer_status(state: HubState, now: float | None = None) -> list[dict[str, Any]]:
    """Primary: the standby hubs allowed to check in, whether they still do,
    and whether their copy of the setup is current."""
    now = time.time() if now is None else now
    out = []
    for p in state.db.list_peers():
        interval = p["info"].get("interval") or 60
        seen = p["last_seen"]
        out.append(
            {
                "name": p["info"].get("hub_name") or p["name"],
                "peer": p["name"],
                "last_checkin_at": seen,
                "in_sync": bool(p["info"].get("in_sync")),
                "interval": interval,
                "online": seen is not None and now - seen < peer_timeout(interval, state.settings.offline_after),
            }
        )
    return out


def hub_info(state: HubState, detail: bool = True) -> dict[str, Any]:
    """This hub's role. With `detail` (logged-in callers only), also how the
    other hub is doing, which includes addresses and error messages."""
    info: dict[str, Any] = {
        "name": state.settings.hub_name,
        "role": state.role,
        "term": state.db.term,
        "writable": state.writable,
        "version": __version__,
    }
    if not detail:
        return info
    info["icon_cdn"] = state.settings.icon_cdn
    info["control"] = control_status(state)
    if state.replicator is not None:
        info["primary"] = state.replicator.status()
    else:
        info["standbys"] = peer_status(state)
    return info


def container_key(node: str, name: str) -> str:
    return f"container:{node}/{name}"


def node_key(node: str) -> str:
    return f"node:{node}"


def _containers(row: Any, address: str | None, update_results: dict[str, Any]) -> list[dict[str, Any]]:
    snapshot = row.snapshot or {}
    arch = node_arch(snapshot)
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
                "url": container_url(c, address, service, snapshot.get("containers") or []),
                "icon": container_icon(c, service.icon if service else None, image_repository(c.get("image", ""))),
                "update": container_update(c, arch, update_results),
            }
        )
    containers.sort(key=lambda c: c.get("name", ""))
    return containers


def build_nodes(state: HubState, now: float | None = None, with_widgets: bool = True) -> list[dict[str, Any]]:
    """Every node with its containers as the dashboard shows them. The
    container part is worked out again only when the node's snapshot, its
    address or a setting (such as update results) changes; callers get
    their own copy of each container."""
    now = time.time() if now is None else now
    settings_rev = state.db.revision("settings")
    update_results: dict[str, Any] | None = None
    configs = state.db.widget_configs() if with_widgets else {}
    cache = state.widgets.cache if with_widgets and state.widgets else {}
    known = state.node_cache
    from .actions import list_actions, wake_for

    all_actions = list_actions(state.db)
    unmanaged = state.commands.unmanaged() if state.commands else {}
    labels = state.db.node_labels()
    nodes = []
    for row in state.db.list_nodes():
        snapshot = row.snapshot or {}
        agent = row.agent_info or {}
        address = row.address or agent.get("address") or None
        key = (row.snapshot_at, address, settings_rev)
        hit = known.get(row.name)
        if hit is None or hit[0] != key or row.snapshot_at is None:
            if update_results is None:
                update_results = state.db.get_setting(UPDATES_SETTING) or {}
            hit = (key, _containers(row, address, update_results))
            known[row.name] = hit
        containers = [dict(c) for c in hit[1]]
        # Whether each update counts as waiting, decided here once so the
        # header badge, the Updates widget and the companion app agree:
        # something Ops can apply, on a container it can update at all.
        for c in containers:
            if c.get("update"):
                c["update"] = {**c["update"], "waiting": c["update"].get("status") in WAITING
                               and not (state.commands and state.commands.cannot_update(c, unmanaged))}
        if with_widgets:
            for c in containers:
                c["widget"] = widget_view(c, configs, cache)
        outages = state.db.list_outages(row.name, since=now - 7 * 86400, limit=50)
        hub_outages = [o for o in outages if o["source"] == "hub"]
        sensor = primary_temp(row)
        tmax, tmax_source = temp_max(row, sensor)
        nodes.append(
            {
                "name": row.name,
                "display_name": labels.get(row.name, row.name),
                "key": node_key(row.name),
                "online": state.is_online(row.name, row.last_seen, now),
                "last_seen": row.last_seen,
                "snapshot_at": row.snapshot_at,
                "address": address,
                "agent_version": agent.get("agent_version") or None,
                "executor": bool(agent.get("executor")),
                # The agent answers log tail requests (its owner turned them on).
                "logs": bool(agent.get("logs")),
                "wake": wake_for(state, row.name, all_actions),
                "host": snapshot.get("host"),
                "icon": node_icon((snapshot.get("host") or {}).get("os")),
                "docker": snapshot.get("docker"),
                "network": snapshot.get("network"),
                "containers": containers,
                "metrics": row.metrics,
                "metrics_at": row.metrics_at,
                "snoozed_until": snoozed_until(state.db, row.name, now),
                # Days until each filling disk is full (see forecast.py).
                "disk_forecast": state.forecasts.get(row.name, {}),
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
    for gone in set(known) - {n["name"] for n in nodes}:
        del known[gone]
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


def build_alerts(nodes: list[dict[str, Any]], hub: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Live problems for the header badge and the top of the Alerts page."""
    alerts = []
    hub = hub or {}
    primary = hub.get("primary")
    if primary and not primary["reachable"]:
        alerts.append(
            {
                "kind": "primary_unreachable",
                "severity": "critical",
                "node": primary.get("name") or "primary",
                "since": primary.get("last_checkin_at"),
                "error": primary.get("error"),
            }
        )
    for p in hub.get("standbys") or []:
        if p["last_checkin_at"] is not None and not p["online"]:
            alerts.append(
                {"kind": "standby_offline", "severity": "warning", "node": p["name"], "since": p["last_checkin_at"]}
            )
    for n in nodes:
        if not n["online"]:
            since = (n["outages"]["open"] or {}).get("started_at") or n["last_seen"]
            alerts.append({"kind": "offline", "severity": "critical", "node": n["name"], "since": since})
        t = n.get("temp")
        if n["online"] and t and t["value"] >= t["max"] * 0.95:
            alerts.append(
                {"kind": "hot", "severity": "warning", "node": n["name"], "value": t["value"], "max": t["max"]}
            )
    alerts += live_disks(nodes)
    alerts += live_problems(nodes)
    return alerts


def saved_layout(state: HubState) -> dict[str, Any]:
    layout = state.db.get_setting("layout") or {}
    return {"version": 1, "groups": [], "hidden": [], "overrides": {}, "links": {}, **layout}


def update_summary(state: HubState, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """For the header badge and the Updates widget. On a standby the
    results are the primary's, copied with the setup."""
    # build_nodes decides what counts (see there): containers Ops can't
    # update at all are listed, but not counted.
    waiting = sum(1 for n in nodes for c in n["containers"] if (c.get("update") or {}).get("waiting"))
    if state.updates is not None:
        status = state.updates.status()
    else:
        results = state.db.get_setting(UPDATES_SETTING) or {}
        status = {"checked_at": results.get("checked_at"), "running": False, "interval": None, "next_at": None}
    return {"waiting": waiting, **status}


def build_dashboard(state: HubState) -> dict[str, Any]:
    nodes = build_nodes(state)
    hub = hub_info(state)
    return {
        "hub": hub,
        "generated_at": time.time(),
        "nodes": nodes,
        "updates": update_summary(state, nodes),
        "security": audit.dashboard_summary(audit.findings(state, nodes)),
        "alerts": build_alerts(nodes, hub),
        "layout": saved_layout(state),
        "theme": state.db.get_setting("theme") or DEFAULT_THEME,
        "density": state.db.get_setting("density") or "auto",
        "background": background.summary(state.db),
        "services": state.services.view() if state.services is not None else {},
    }
