# SPDX-License-Identifier: AGPL-3.0-or-later
"""The image cleanup report and container log tails, read from agents on request."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from ..ondemand import DEFAULT_LINES, MAX_LINES, ReadError
from ..state import HubState
from .deps import get_caller, get_state, require_admin

router = APIRouter()
log = logging.getLogger("ops.ondemand")


@router.get("/images", tags=["images"], dependencies=[Depends(require_admin)])
def images(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """The image cleanup report from the image lists read last (kept in
    memory only). Read-only: Ops never removes images."""
    return state.reads.image_report()


@router.post("/images/refresh", tags=["images"], dependencies=[Depends(require_admin)])
async def refresh_images(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Read every connected node's image list again (at most every 30
    seconds) and return the report. Changes nothing, so a standby may too."""
    await state.reads.refresh_images()
    return state.reads.image_report()


@router.get("/nodes/{node}/containers/{container}/logs", tags=["nodes"], dependencies=[Depends(require_admin)])
async def container_logs(
    node: str,
    container: str,
    request: Request,
    response: Response,
    lines: int = Query(DEFAULT_LINES, ge=1, le=MAX_LINES),
    state: HubState = Depends(get_state),
) -> dict[str, Any]:
    """The last lines of one container's log, read from its agent now.
    Only when the node's owner turned log reading on in the agent; the
    lines are passed on and never stored."""
    try:
        result = await state.reads.tail(node, container, lines)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except ReadError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    # Who read which log is worth knowing later; the lines themselves never
    # reach the hub's log.
    log.info("%s read the last %d log lines of %s on %s", get_caller(request, state).label(request), lines,
             container, node)
    response.headers["Cache-Control"] = "no-store"
    return result
