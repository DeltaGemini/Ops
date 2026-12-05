# SPDX-License-Identifier: AGPL-3.0-or-later
"""For companion devices and live tiles: summary, event and live streams, device tokens."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from ..models import (
    TokenBody,
)
from ..state import HubState
from .deps import get_state, need, require_admin, require_writable

router = APIRouter()

# --- companion apps -----------------------------------------------------------


@router.get("/summary", tags=["companion"], dependencies=[Depends(need("read"))])
def get_summary(containers: bool = Query(False), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """A compact status summary for widgets: per node online state,
    temperature, CPU, memory, container counts, updates waiting and alerts,
    plus this hub's role and term. With containers=true, each container's
    state, health and whether an update waits."""
    from ..companion import summary

    return summary(state, containers=containers)


@router.get("/events", tags=["companion"], dependencies=[Depends(need("read"))])
async def get_events(request: Request, state: HubState = Depends(get_state)) -> StreamingResponse:
    """Server-Sent Events: a `summary` event (the same body as /summary) at
    once and whenever it changes, checked every 5 seconds, and a keep-alive
    comment every 25 seconds."""
    from ..companion import MAX_STREAMS, events

    if state.streams.open >= MAX_STREAMS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many open event streams")
    state.streams.open += 1

    async def body():
        try:
            async for chunk in events(state, request.is_disconnected):
                yield chunk
        finally:
            state.streams.open -= 1

    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/live", tags=["dashboard"], dependencies=[Depends(require_admin)])
async def get_live(request: Request, state: HubState = Depends(get_state)) -> StreamingResponse:
    """Server-Sent Events for live tiles: a `live` event per node reading
    ({node, metrics}, the metrics in the same shape as the stored ones)
    while the stream is open. The hub asks agents for readings only while
    someone is watching. 404 when live tiles are off (OPS_LIVE_INTERVAL=0)."""
    from ..live import MAX_STREAMS

    live = state.live
    if live is None or not live.enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Live tiles are off on this hub")
    if len(live.queues) >= MAX_STREAMS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many open live streams")
    return StreamingResponse(live.stream(request.is_disconnected), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/tokens", tags=["companion"], dependencies=[Depends(require_admin)])
def get_tokens(state: HubState = Depends(get_state)) -> dict[str, Any]:
    from .. import tokens

    return {"tokens": [tokens.public(state.db, t) for t in tokens.list_tokens(state.db)], "scopes": list(tokens.SCOPES)}


@router.post("/tokens", tags=["companion"], dependencies=[Depends(require_admin), Depends(require_writable)])
def create_token(body: TokenBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Make a device token. The token is in this answer only; Ops keeps its hash."""
    from .. import tokens

    try:
        record, token = tokens.create(state.db, body.name, list(body.scopes))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {**tokens.public(state.db, record), "token": token}


@router.delete("/tokens/{token_id}", tags=["companion"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_token(token_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from .. import tokens

    if not tokens.revoke(state.db, token_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such token")
    return {"ok": True}
