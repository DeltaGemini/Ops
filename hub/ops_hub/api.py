# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versioned REST API under /api/v1, used by the web UI and any client."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from . import metrics as history
from .dashboard import build_alerts, build_dashboard, build_nodes, hub_info
from .models import Layout, LoginBody, NodePatch, ThemeBody
from .security import SESSION_COOKIE
from .state import HubState
from .themes import list_themes


def get_state(request: Request) -> HubState:
    return request.app.state.hub


def require_admin(request: Request, state: HubState = Depends(get_state)) -> None:
    if not state.sessions.valid(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required")


def require_writable(state: HubState = Depends(get_state)) -> None:
    if not state.settings.writable:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This hub is a read-only standby. Make changes on the primary hub.",
        )


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


router = APIRouter(prefix="/api/v1")


# --- public ---------------------------------------------------------------


@router.get("/health", tags=["hub"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/hub", tags=["hub"])
def get_hub(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Role and term of this hub, so clients can find the primary."""
    return hub_info(state)


# --- auth -----------------------------------------------------------------


@router.post("/auth/login", tags=["auth"])
def login(body: LoginBody, request: Request, response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    client = _client(request)
    wait = state.throttle.locked(client)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many failed attempts. Try again in {int(wait) + 1} s.",
        )
    if not state.password.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "No admin password is configured on this hub.")
    if not state.password.check(body.password):
        state.throttle.failed(client)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong password")
    state.throttle.succeeded(client)
    response.set_cookie(
        SESSION_COOKIE,
        state.sessions.issue(),
        max_age=state.sessions.lifetime,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/",
    )
    return {"ok": True}


@router.post("/auth/logout", tags=["auth"])
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me", tags=["auth"], dependencies=[Depends(require_admin)])
def me() -> dict[str, str]:
    return {"user": "admin"}


# --- dashboard ------------------------------------------------------------


@router.get("/dashboard", tags=["dashboard"], dependencies=[Depends(require_admin)])
def dashboard(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Everything the dashboard needs in one call, from cached data."""
    return build_dashboard(state)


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
    containers, the temperature sensor and maximum used for its chart, and
    each fan's maximum. Only the fields sent are changed."""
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
        "live": build_alerts(build_nodes(state)),
        "ntfy": {"configured": state.notifier.configured, "server": state.notifier.server},
        "sends_alerts": state.settings.writable,
    }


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


@router.get("/layout", tags=["layout"], dependencies=[Depends(require_admin)])
def get_layout(state: HubState = Depends(get_state)) -> dict[str, Any]:
    return state.db.get_setting("layout") or Layout().model_dump()


@router.put("/layout", tags=["layout"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_layout(body: Layout, state: HubState = Depends(get_state)) -> dict[str, Any]:
    layout = body.model_dump(exclude_none=True)
    state.db.set_setting("layout", layout)
    return layout


@router.get("/themes", tags=["theme"], dependencies=[Depends(require_admin)])
def themes(state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    return list_themes(state.settings.themes_dir)


@router.put("/theme", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_theme(body: ThemeBody, state: HubState = Depends(get_state)) -> dict[str, str]:
    if body.theme not in {t["id"] for t in list_themes(state.settings.themes_dir)}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such theme")
    state.db.set_setting("theme", body.theme)
    return {"theme": body.theme}
