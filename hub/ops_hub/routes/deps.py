# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dependencies shared by the API routes: the hub state, who is calling, and whether this hub may make changes."""

from __future__ import annotations


from fastapi import Depends, HTTPException, Request, status

from .. import guard
from ..security import SESSION_COOKIE
from ..state import HubState

def get_state(request: Request) -> HubState:
    return request.app.state.hub


def require_admin(request: Request, state: HubState = Depends(get_state)) -> None:
    if not state.sessions.valid(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login required")


class Caller:
    """Who is calling: the admin (session cookie) or a device token."""

    def __init__(self, kind: str, name: str, scopes: tuple[str, ...]):
        self.kind, self.name, self.scopes = kind, name, scopes

    @property
    def admin(self) -> bool:
        return self.kind == "admin"

    def label(self, request: Request) -> str:
        return f"admin ({_client(request)})" if self.admin else f"device {self.name}"


def get_caller(request: Request, state: HubState = Depends(get_state)) -> Caller:
    if state.sessions.valid(request.cookies.get(SESSION_COOKIE)):
        return Caller("admin", "admin", ("read", "actions", "updates"))
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer " and state.tokens is not None:
        record = state.tokens.verify(state.db, auth[7:].strip())
        if record is not None:
            return Caller("token", record["name"], tuple(record["scopes"]))
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login or a device token required",
                        headers={"WWW-Authenticate": "Bearer"})


def need(scope: str):
    """The admin, or a device token with this scope."""

    def check(caller: Caller = Depends(get_caller)) -> Caller:
        if scope not in caller.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This device token lacks the {scope} scope")
        return caller

    return check


def require_writable(state: HubState = Depends(get_state)) -> None:
    if not state.writable:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This hub is a read-only standby. Make changes on the primary hub.",
        )


def _client(request: Request) -> str:
    state: HubState = request.app.state.hub
    return guard.client_address(request.scope, state.settings.trusted_proxies)
