# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent endpoint.

Agents connect out to the hub over a WebSocket on the TLS listener and
authenticate with their per-node key. The hub never connects to a node.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Annotated, Union

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import Field, TypeAdapter, ValidationError

from . import __version__
from . import metrics as history
from .models import Heartbeat, Hello, Metrics, OutageReport, Snapshot
from .replication import MIN_REQUEST_GAP, REPLICA_PATH
from .state import HubState

log = logging.getLogger("ops.agents")

AgentMessage = TypeAdapter(
    Annotated[Union[Hello, Snapshot, Heartbeat, Metrics, OutageReport], Field(discriminator="type")]
)

MAX_MESSAGES_PER_MINUTE = 120


def _bearer(ws: WebSocket | Request) -> str | None:
    header = ws.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


MAX_OUTAGE = 30 * 86400


def record_agent_outages(state: HubState, name: str, report: OutageReport, now: float | None = None) -> int:
    """Keep the node's own account of when it lost the hub. Implausible
    entries (in the future, backwards, or longer than 30 days) are dropped."""
    now = time.time() if now is None else now
    rows = [
        (o.start, o.end, o.local_network)
        for o in report.outages
        if 0 < o.start < o.end <= now + 300 and o.end - o.start <= MAX_OUTAGE
    ]
    added = 0
    for db in state.writers(name):
        db.touch_node(name)
        if rows:
            added = db.add_agent_outages(name, rows)
    return added


def create_agent_app(state: HubState) -> FastAPI:
    from .app import NO_TELEMETRY

    app = FastAPI(
        title="Ops agent endpoint",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        telemetry=NO_TELEMETRY,
    )

    @app.websocket("/agent/v1/connect")
    async def connect(ws: WebSocket) -> None:
        key = _bearer(ws)
        name = state.db.node_for_key(key) if key else None
        if name is None:
            log.warning("agent connection refused: unknown key from %s", ws.client.host if ws.client else "?")
            await ws.close(code=1008)
            return

        await ws.accept()
        previous = state.connections.get(name)
        state.connections[name] = ws
        if previous is not None:
            log.info("node %s reconnected; closing its previous connection", name)
            try:
                await previous.close(code=1000)
            except Exception:  # noqa: BLE001 - the old socket may already be gone
                pass

        log.info("node %s connected", name)
        for db in state.writers(name):
            db.touch_node(name)
        await ws.send_json(
            {
                "type": "welcome",
                "hub_name": state.settings.hub_name,
                "hub_version": __version__,
                "role": state.settings.role,
                "term": state.db.term,
                "interval": state.settings.agent_interval,
            }
        )

        timeout = max(60.0, state.settings.agent_interval * 6)
        window_start, count = time.monotonic(), 0
        try:
            while True:
                text = await asyncio.wait_for(ws.receive_text(), timeout=timeout)
                count += 1
                if time.monotonic() - window_start > 60:
                    window_start, count = time.monotonic(), 1
                if count > MAX_MESSAGES_PER_MINUTE:
                    log.warning("node %s is sending too many messages; disconnecting", name)
                    await ws.close(code=1008)
                    return
                try:
                    msg = AgentMessage.validate_python(json.loads(text))
                except (json.JSONDecodeError, ValidationError) as exc:
                    log.warning("node %s sent an invalid message: %s", name, str(exc)[:200])
                    continue
                if isinstance(msg, OutageReport):
                    record_agent_outages(state, name, msg)
                    continue
                for db in state.writers(name):
                    if isinstance(msg, Hello):
                        db.set_agent_info(name, msg.model_dump(exclude={"type"}))
                    elif isinstance(msg, Snapshot):
                        db.set_snapshot(name, msg.model_dump(exclude={"type"}))
                    elif isinstance(msg, Metrics):
                        history.record(db, name, msg.model_dump(exclude={"type"}))
                    else:
                        db.touch_node(name)
        except asyncio.TimeoutError:
            log.info("node %s went quiet; closing its connection", name)
            try:
                await ws.close(code=1001)
            except Exception:  # noqa: BLE001
                pass
        except WebSocketDisconnect:
            pass
        finally:
            if state.connections.get(name) is ws:
                del state.connections[name]
                log.info("node %s disconnected", name)

    last_copy: dict[str, float] = {}

    @app.get(REPLICA_PATH, include_in_schema=False)
    async def replica(request: Request) -> Response:
        """A consistent copy of this hub's database, for a registered standby."""
        key = _bearer(request)
        peer = state.db.peer_for_key(key) if key else None
        if peer is None:
            log.warning("database copy refused: unknown key from %s", request.client.host if request.client else "?")
            return Response("Unknown peer key", status_code=401)
        if not state.settings.writable:
            return Response("This hub is a standby; copy from the primary.", status_code=409)
        now = time.monotonic()
        if now - last_copy.get(peer, -MIN_REQUEST_GAP) < MIN_REQUEST_GAP:
            return Response("Too many requests", status_code=429)
        last_copy[peer] = now
        interval = request.headers.get("x-ops-replica-interval", "")
        state.db.touch_peer(
            peer,
            {
                "hub_name": request.headers.get("x-ops-hub-name", "")[:64],
                "version": request.headers.get("user-agent", "")[:64],
                "interval": int(interval) if interval.isdigit() else None,
                "address": request.client.host if request.client else None,
            },
        )
        data = await asyncio.to_thread(state.db.snapshot)
        return Response(
            data,
            media_type="application/gzip",
            headers={
                "X-Ops-Hub-Name": state.settings.hub_name,
                "X-Ops-Term": str(state.db.term),
                "Cache-Control": "no-store",
            },
        )

    return app
