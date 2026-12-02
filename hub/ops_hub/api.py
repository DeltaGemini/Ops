# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versioned REST API under /api/v1, used by the web UI and any client."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from .dashboard import build_dashboard, build_nodes, hub_info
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
def patch_node(name: str, body: NodePatch, state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Set the address used to build links to a node's containers."""
    if not state.db.set_node_address(name, (body.address or "").strip() or None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such node")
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
