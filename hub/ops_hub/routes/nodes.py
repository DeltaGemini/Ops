# SPDX-License-Identifier: AGPL-3.0-or-later
"""The dashboard, nodes, metrics history, outages and alerts."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from .. import metrics as history
from ..dashboard import build_alerts, build_dashboard, build_nodes, hub_info
from ..models import (
    NodePatch,
    NotificationKinds,
    PowerBody,
    SnoozeBody,
)
from ..ntfy import KIND_IDS, KINDS_SETTING, kinds_view
from ..state import HubState
from .deps import Caller, get_caller, get_state, require_admin, require_writable

router = APIRouter()

# --- dashboard ------------------------------------------------------------


@router.get("/dashboard", tags=["dashboard"], dependencies=[Depends(require_admin)])
def dashboard(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Everything the dashboard needs in one call, from cached data."""
    return build_dashboard(state)


@router.get("/timeline", tags=["dashboard"], dependencies=[Depends(require_admin)])
async def timeline(
    since: float = Query(..., description="Unix time; at most 30 days ago"),
    state: HubState = Depends(get_state),
) -> dict[str, Any]:
    """What changed since `since`: outages, updates, actions and new
    security findings, newest first."""
    import asyncio
    import time

    from .. import timeline as tl

    now = time.time()
    since = max(since, now - 30 * 86400)
    return {"since": since, "events": await asyncio.to_thread(tl.events, state, since, now)}


@router.get("/nodes", tags=["nodes"], dependencies=[Depends(require_admin)])
def nodes(state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    return build_nodes(state)


@router.patch(
    "/nodes/{name}",
    tags=["nodes"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def patch_node(name: str, body: NodePatch, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Change a node's settings: the address used for links to its
    containers, the temperature sensor and maximum used for its chart, each
    fan's maximum, and which sensors and fans are switched off. Only the
    fields sent are changed."""
    node = state.db.get_node(name)
    if node is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
    sent = body.model_fields_set
    if "address" in sent:
        state.db.set_node_address(name, (body.address or "").strip() or None)
    prefs = dict(node.prefs or {})
    for field in ("temp_max", "temp_sensor"):
        if field in sent:
            value = getattr(body, field)
            if value is None:
                prefs.pop(field, None)
            else:
                prefs[field] = value
    if "fan_max" in sent:
        fans = dict(prefs.get("fan_max") or {})
        for label, value in (body.fan_max or {}).items():
            if value is None:
                fans.pop(label, None)
            else:
                fans[label] = value
        prefs["fan_max"] = fans
    if "names" in sent:
        names = dict(prefs.get("names") or {})
        for key, value in (body.names or {}).items():
            value = (value or "").strip()
            if value:
                names[key] = value
            else:
                names.pop(key, None)
        if len(names) > 200:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many names")
        if names:
            prefs["names"] = names
        else:
            prefs.pop("names", None)
    for field in ("hidden_temps", "hidden_fans"):
        if field in sent:
            labels = sorted(set(getattr(body, field) or []))
            if labels:
                prefs[field] = labels
            else:
                prefs.pop(field, None)
    state.db.set_node_prefs(name, prefs)
    return {"ok": True, "prefs": prefs}


@router.get("/nodes/{name}/metrics", tags=["nodes"], dependencies=[Depends(require_admin)])
def node_metrics(
    name: str,
    window: str = Query(history.DEFAULT_WINDOW, pattern="^(" + "|".join(history.WINDOWS) + ")$"),
    state: HubState = Depends(get_state),
) -> dict[str, Any]:
    """History for the combined temperature and fan chart, plus CPU and
    memory. Missing samples (node offline) are gaps, not zeros."""
    node = state.db.get_node(name)
    if node is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
    return history.chart(state.db, node, window)


@router.get("/outages", tags=["alerts"], dependencies=[Depends(require_admin)])
def outages(
    node: str | None = Query(None, max_length=64),
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(200, ge=1, le=1000),
    state: HubState = Depends(get_state),
) -> list[dict[str, Any]]:
    """Outage history from both sides: 'hub' rows are when the hub lost
    contact, 'agent' rows are the node's own account, with whether its local
    network was up."""
    import time

    return state.db.list_outages(node, since=time.time() - days * 86400, limit=limit)


@router.get("/alerts", tags=["alerts"], dependencies=[Depends(require_admin)])
def alerts(state: HubState = Depends(get_state)) -> dict[str, Any]:
    return {
        "live": build_alerts(build_nodes(state), hub_info(state)),
        "ntfy": {"configured": state.notifier.configured, "server": state.notifier.server},
        "sends_alerts": state.writable,
        "kinds": kinds_view(state.db.get_setting(KINDS_SETTING)),
    }


@router.put(
    "/alerts/kinds",
    tags=["alerts"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def set_alert_kinds(body: NotificationKinds, state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    """Turn kinds of ntfy notification on or off. The standby gets the
    choices with the setup copy."""
    unknown = sorted(set(body.kinds) - KIND_IDS)
    if unknown:
        raise HTTPException(422, f"Unknown notification kind: {', '.join(unknown)}")
    chosen = {**(state.db.get_setting(KINDS_SETTING) or {}), **body.kinds}
    state.db.set_setting(KINDS_SETTING, chosen)
    return kinds_view(chosen)


@router.post(
    "/alerts/test",
    tags=["alerts"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def test_alert(state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Send a test notification through ntfy."""
    if not state.notifier.configured:
        raise HTTPException(status.HTTP_409_CONFLICT, "ntfy is not configured on this hub.")
    ok = await state.notifier.send(
        "Ops test alert", f"Alerts from hub {state.settings.hub_name} reach this topic.", "low", ["white_check_mark"]
    )
    if not ok:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "ntfy did not accept the message. Check the hub's log.")
    return {"ok": True}


@router.put(
    "/nodes/{name}/snooze",
    tags=["nodes"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def snooze_node(name: str, body: SnoozeBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Pause the node's offline, back and running-hot notifications for a
    while (outages are still recorded); hours 0 ends it. The standby gets
    it with the setup copy, so it stays quiet too."""
    import time

    from ..monitor import SNOOZE_SETTING

    if state.db.get_node(name) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
    now = time.time()
    snoozed = {n: u for n, u in (state.db.get_setting(SNOOZE_SETTING) or {}).items() if u > now}
    if body.hours > 0:
        snoozed[name] = now + body.hours * 3600
    else:
        snoozed.pop(name, None)
    state.db.set_setting(SNOOZE_SETTING, snoozed)
    return {"node": name, "snoozed_until": snoozed.get(name)}


@router.post(
    "/nodes/{name}/power",
    tags=["nodes"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def power_node(name: str, body: PowerBody, request: Request, state: HubState = Depends(get_state),
                     caller: Caller = Depends(get_caller)) -> dict[str, Any]:
    """Shut a node down or reboot it through its executor, which refuses
    unless its config turns power control on. The answer comes before the
    node goes down; the run is recorded with the action runs. Wake sends
    Wake-on-LAN with the wake action that names this node."""
    from .. import actions

    if body.action == "wake":
        try:
            return await actions.wake_node(state, name, who=caller.label(request))
        except actions.ActionError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    if not body.confirm:
        raise HTTPException(422, f"Confirm the {body.action} first.")
    try:
        return await actions.power(state, name, body.action, who=caller.label(request))
    except actions.ActionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
