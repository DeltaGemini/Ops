# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versioned REST API under /api/v1, used by the web UI and any client.

The routes live in ops_hub.routes, one module per area; this module puts
them together under one prefix, in a fixed order.
"""

from __future__ import annotations

from fastapi import APIRouter

from .routes import (
    actions,
    auth,
    backups,
    companion,
    control,
    layout,
    nodes,
    ondemand,
    security,
    updates,
)
from .routes.auth import set_session_cookie
from .routes.deps import (
    Caller,
    get_caller,
    get_state,
    need,
    require_admin,
    require_writable,
)

router = APIRouter(prefix="/api/v1")
for _area in (auth, backups, nodes, updates, security, control, layout, actions, companion, ondemand):
    router.include_router(_area.router)

__all__ = ["Caller", "get_caller", "get_state", "need", "require_admin", "require_writable", "router",
           "set_session_cookie"]
