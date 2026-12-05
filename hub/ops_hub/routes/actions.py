# SPDX-License-Identifier: AGPL-3.0-or-later
"""Named actions such as Wake-on-LAN."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..models import (
    ActionBody,
)
from ..state import HubState
from .deps import Caller, get_state, need, require_admin, require_writable

router = APIRouter()

# --- actions ------------------------------------------------------------------


@router.get("/actions", tags=["actions"])
def get_actions(state: HubState = Depends(get_state), caller: Caller = Depends(need("read"))) -> dict[str, Any]:
    """Named actions. Device tokens get each action's name and whether it can
    run now, not its MAC address or senders."""
    from .. import actions

    items = [actions.public(a, state, full=caller.admin) for a in actions.list_actions(state.db)]
    if not caller.admin:
        return {"actions": items, "writable": state.writable}
    return {"actions": items, "runs": actions.runs(state.db)[:20], "writable": state.writable}


@router.put("/actions", tags=["actions"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_action(body: ActionBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    from .. import actions

    known = {n.name for n in state.db.list_nodes()}
    unknown = [n for n in [*body.senders, *([body.node] if body.node else [])] if n not in known]
    if unknown:
        raise HTTPException(422, f"Unknown node: {', '.join(unknown)}")
    try:
        action = actions.put_action(state.db, body.model_dump())
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return actions.public(action, state)


@router.delete("/actions/{action_id}", tags=["actions"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_action(action_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from .. import actions

    if not actions.delete_action(state.db, action_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action")
    return {"ok": True}


@router.post("/actions/{action_id}/run", tags=["actions"])
async def run_action(action_id: str, request: Request, state: HubState = Depends(get_state),
                     caller: Caller = Depends(need("actions"))) -> dict[str, Any]:
    """Run a named action. Only the hub in control runs actions (409 here
    means: ask the other hub)."""
    from .. import actions

    try:
        entry = await actions.run(state, action_id, who=caller.label(request))
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such action") from None
    except actions.ActionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return entry
