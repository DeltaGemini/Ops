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
from . import control, hostcheck
from . import metrics as history
from . import scans as scanning
from .models import (ExecResult, Heartbeat, Hello, HostReportMessage, ImagesResult, LiveMetrics, LogsResult, Metrics,
                     OutageReport, PortScanResult, ScanResult, Snapshot, WorkerPoll)
from .replication import CHECKIN_PATH, COPY_PATH, MAX_SETUP, MIN_REQUEST_GAP, SETUP_PATH
from .state import HubState

log = logging.getLogger("ops.agents")

AgentMessage = TypeAdapter(
    Annotated[Union[Hello, Snapshot, Heartbeat, Metrics, LiveMetrics, OutageReport, ExecResult, HostReportMessage,
                    ImagesResult, LogsResult], Field(discriminator="type")]
)

AGENT_BODY_LIMIT = 2 * 1024 * 1024 + 64 * 1024  # a scan result is the largest
MAX_MESSAGES_PER_MINUTE = 200  # live readings add up to 60 a minute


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
    state.db.touch_node(name)
    return state.db.add_agent_outages(name, rows) if rows else 0


def create_agent_app(state: HubState) -> FastAPI:
    from .app import NO_TELEMETRY

    app = FastAPI(
        title="Ops agent endpoint",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        telemetry=NO_TELEMETRY,
    )

    from .guard import Guard

    # Bodies are read only after the key is checked, but a size limit
    # before anything is read keeps a stranger from filling memory.
    app.add_middleware(Guard, limit=AGENT_BODY_LIMIT, settings=state.settings,
                       limits={COPY_PATH: MAX_SETUP + 64 * 1024})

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
        state.db.touch_node(name)
        await ws.send_json(
            {
                "type": "welcome",
                "hub_name": state.settings.hub_name,
                "hub_version": __version__,
                "role": state.role,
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
                if isinstance(msg, HostReportMessage):
                    hostcheck.store(state.db, name, msg.report)
                    continue
                if isinstance(msg, LiveMetrics):
                    if state.live is not None:
                        state.live.publish(name, msg.model_dump(exclude={"type"}))
                    continue
                if isinstance(msg, ExecResult):
                    if state.commands is not None:
                        state.commands.resolve(msg.request, msg.result)
                    continue
                if isinstance(msg, (ImagesResult, LogsResult)):
                    # Only answers to this node's own requests are taken.
                    if state.reads is not None:
                        state.reads.resolve(name, msg.request, msg.result)
                    continue
                db = state.db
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
                if state.live is not None:
                    state.live.forget(name)
                log.info("node %s disconnected", name)

    last_call: dict[tuple[str, str], float] = {}

    def peer_of(request: Request, endpoint: str) -> str | Response:
        key = _bearer(request)
        peer = state.db.peer_for_key(key) if key else None
        if peer is None:
            log.warning("peer request refused: unknown key from %s", request.client.host if request.client else "?")
            return Response("Unknown peer key", status_code=401)
        if state.settings.role != "primary":
            return Response("This hub is a standby; ask the primary.", status_code=409)
        now = time.monotonic()
        if now - last_call.get((peer, endpoint), -MIN_REQUEST_GAP) < MIN_REQUEST_GAP:
            return Response("Too many requests", status_code=429)
        last_call[(peer, endpoint)] = now
        return peer

    def answer(data: dict) -> Response:
        return Response(
            json.dumps(data, separators=(",", ":")),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get(CHECKIN_PATH, include_in_schema=False)
    async def checkin(request: Request) -> Response:
        """A standby says it's alive and learns whether the setup changed."""
        peer = peer_of(request, "checkin")
        if isinstance(peer, Response):
            return peer
        interval = request.headers.get("x-ops-peer-interval", "")
        their_role = request.headers.get("x-ops-role", "standby")
        their_term = request.headers.get("x-ops-term", "")
        their_term = int(their_term) if their_term.isdigit() else None
        if control.should_step_down(state, their_role, their_term):
            took = request.headers.get("x-ops-took-over-at", "")
            try:
                took_at = float(took) if took else None
            except ValueError:
                took_at = None
            control.step_down(state, request.headers.get("x-ops-hub-name", "")[:64] or peer, their_term, took_at)
        elif their_term is not None:
            control.note_peer_term(state.db, their_term)
        version = await asyncio.to_thread(state.db.setup_version)
        state.db.touch_peer(
            peer,
            {
                "hub_name": request.headers.get("x-ops-hub-name", "")[:64],
                "version": request.headers.get("user-agent", "")[:64],
                "interval": int(interval) if interval.isdigit() else None,
                "address": request.client.host if request.client else None,
                "in_sync": request.headers.get("x-ops-setup-version", "") == version,
            },
        )
        return answer(
            {
                "hub_name": state.settings.hub_name,
                "version": __version__,
                "term": state.db.term,
                "role": state.role,
                "setup_version": version,
                # While the standby is in control: the version of the copy
                # this hub last took from it.
                "copy_version": control.control(state.db).get("copy_version"),
            }
        )

    @app.get(SETUP_PATH, include_in_schema=False)
    async def setup(request: Request) -> Response:
        """The setup a standby copies (see Database.export_setup)."""
        peer = peer_of(request, "setup")
        if isinstance(peer, Response):
            return peer
        if not state.writable:
            return Response("The standby is in control; this hub doesn't hand out its setup.", status_code=409)
        have = _have_settings(request.headers.get("X-Ops-Have-Settings"))
        return answer(await asyncio.to_thread(state.db.export_setup, have))

    @app.post(COPY_PATH, include_in_schema=False)
    async def takeover_copy(request: Request) -> Response:
        """While the standby is in control, it sends its setup and update
        history here, so they're in place when control is handed back."""
        peer = peer_of(request, "copy")
        if isinstance(peer, Response):
            return peer
        body = await request.body()
        if len(body) > MAX_SETUP:
            return Response("Too large", status_code=413)
        try:
            copy = json.loads(body)
            if not isinstance(copy, dict):
                raise ValueError("not an object")
            await asyncio.to_thread(control.accept_copy, state, copy)
        except control.ControlError as exc:
            return Response(str(exc), status_code=409)
        except (ValueError, KeyError, TypeError) as exc:
            return Response(f"Bad copy: {str(exc)[:200]}", status_code=400)
        log.info("took in the setup and update history from %s, which is in control", peer)
        return answer({"ok": True, "copy_version": copy.get("version")})

    # --- scanner worker ------------------------------------------------------

    MAX_RESULT = 2 * 1024 * 1024

    def worker_of(request: Request, endpoint: str, gap: float = 2.0) -> str | Response:
        key = _bearer(request)
        worker = scanning.worker_for_key(state.db, key) if key else None
        if worker is None:
            log.warning("worker request refused: unknown key from %s", request.client.host if request.client else "?")
            return Response("Unknown worker key", status_code=401)
        if not state.writable or state.scans is None:
            return Response("This hub isn't in control; ask the other hub.", status_code=409)
        now = time.monotonic()
        if now - last_call.get((f"worker:{worker}", endpoint), -gap) < gap:
            return Response("Too many requests", status_code=429)
        last_call[(f"worker:{worker}", endpoint)] = now
        return worker

    async def body_of(request: Request, model: type, limit: int):
        body = await request.body()
        if len(body) > limit:
            return Response("Too large", status_code=413)
        try:
            return model.model_validate_json(body or b"{}")
        except ValidationError as exc:
            return Response(f"Bad request: {str(exc)[:300]}", status_code=400)

    @app.post("/worker/v1/hello", include_in_schema=False)
    async def worker_hello(request: Request) -> Response:
        """The worker checks its key (ops-worker check). Hands out nothing."""
        worker = worker_of(request, "hello")
        if isinstance(worker, Response):
            return worker
        return answer({"ok": True, "hub_name": state.settings.hub_name, "worker": worker})

    @app.post("/worker/v1/poll", include_in_schema=False)
    async def worker_poll(request: Request) -> Response:
        """The worker asks for an image to scan."""
        worker = worker_of(request, "poll")
        if isinstance(worker, Response):
            return worker
        info = await body_of(request, WorkerPoll, 16 * 1024)
        if isinstance(info, Response):
            return info
        return answer(await asyncio.to_thread(state.scans.poll, worker, info))

    @app.post("/worker/v1/results", include_in_schema=False)
    async def worker_results(request: Request) -> Response:
        """The worker reports one scan."""
        worker = worker_of(request, "results", gap=0)
        if isinstance(worker, Response):
            return worker
        result = await body_of(request, ScanResult, MAX_RESULT)
        if isinstance(result, Response):
            return result
        kept = await asyncio.to_thread(state.scans.record, worker, result)
        if not kept:
            return Response("That image wasn't asked for and isn't in use", status_code=409)
        log.info("worker %s scanned %s: %s", worker, result.digest[:19],
                 "ok" if result.ok else (result.error or "failed")[:200])
        return answer({"ok": True})

    @app.post("/worker/v1/ports", include_in_schema=False)
    async def worker_ports(request: Request) -> Response:
        """The worker reports one port scan."""
        worker = worker_of(request, "ports", gap=0)
        if isinstance(worker, Response):
            return worker
        result = await body_of(request, PortScanResult, 64 * 1024)
        if isinstance(result, Response):
            return result
        kept = await asyncio.to_thread(state.scans.record_ports, worker, result)
        if not kept:
            return Response("That node wasn't asked for", status_code=409)
        log.info("worker %s scanned the ports of %s: %s", worker, result.id,
                 f"{len(result.open)} open" if result.ok else (result.error or "failed")[:200])
        return answer({"ok": True})

    return app


def _have_settings(raw: str | None) -> dict[str, str] | None:
    """The standby's {setting: digest}, from its X-Ops-Have-Settings header;
    None when missing or not usable (then the whole setup is sent)."""
    if not raw or len(raw) > 32768:
        return None
    try:
        have = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(have, dict):
        return None
    return {k: v for k, v in have.items() if isinstance(k, str) and isinstance(v, str)}
