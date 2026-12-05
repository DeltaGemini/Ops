# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health, hub info and admin login."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..dashboard import hub_info
from ..models import (
    LoginBody,
)
from .. import guard
from ..security import SESSION_COOKIE
from ..state import HubState
from .deps import _client, get_state, require_admin

router = APIRouter()

# --- public ---------------------------------------------------------------


@router.get("/health", tags=["hub"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/hub", tags=["hub"])
def get_hub(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Role and term of this hub, so clients can find the primary."""
    return hub_info(state, detail=False)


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
    set_session_cookie(response, request, state.sessions.issue(remember=body.remember),
                       state.sessions.lifetime if body.remember else None)
    return {"ok": True}


def set_session_cookie(response: Response, request: Request, token: str, max_age: int | None) -> None:
    """The admin session cookie. SameSite=Lax, not Strict: the browser then
    sends it when you follow a link to the dashboard from another page (a
    bookmark page, another dashboard), so you stay signed in. Changes are
    still safe from other sites: every change is a POST, PUT, PATCH or
    DELETE with a JSON body, which Lax never sends cross-site."""
    settings = request.app.state.hub.settings
    secure = {"on": True, "off": False}.get(settings.cookie_secure,
                                            guard.scheme(request.scope, settings.trusted_proxies) == "https")
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


@router.post("/auth/logout", tags=["auth"])
def logout(request: Request, response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Sign this browser out. The session is ended on the hub too, so a
    copy of the cookie stops working."""
    state.sessions.end(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/auth/logout-all", tags=["auth"], dependencies=[Depends(require_admin)])
def logout_all(response: Response, state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Sign out everywhere: every browser signed in to this hub, this one
    included, has to sign in again."""
    state.sessions.end_all()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me", tags=["auth"], dependencies=[Depends(require_admin)])
def me() -> dict[str, str]:
    return {"user": "admin"}
