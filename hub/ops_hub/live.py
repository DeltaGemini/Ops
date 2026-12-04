# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live tiles: quick readings while a dashboard is open.

While at least one browser has the live stream open, the hub asks every
connected agent, over the connection the agent already holds, for a
reading every `OPS_LIVE_INTERVAL` seconds (2 by default; 0 turns live
tiles off). The request lasts 30 seconds and is renewed every 10 while a
dashboard stays open, so agents stop on their own when nobody is watching
or the hub goes away. Readings are passed straight to the open dashboards
and kept only in memory, as the latest reading per node; the stored
metrics (charts, history) keep their own interval.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("ops.live")

RENEW_EVERY = 10.0  # seconds between renewed requests to agents
SPAN = 30.0  # how long one request lasts on the agent
HEARTBEAT = 25.0
MAX_STREAMS = 20
QUEUE = 64


@dataclass
class Live:
    state: Any
    every: float = 2.0
    latest: dict[str, dict[str, Any]] = field(default_factory=dict)
    queues: set = field(default_factory=set)
    _kick: asyncio.Event | None = None

    @property
    def enabled(self) -> bool:
        return self.every > 0

    @property
    def kick(self) -> asyncio.Event:
        if self._kick is None:
            self._kick = asyncio.Event()
        return self._kick

    async def ask(self) -> None:
        """Ask every connected agent for readings for the next SPAN seconds."""
        msg = {"type": "live", "every": self.every, "for": SPAN}
        for name, ws in list(self.state.connections.items()):
            try:
                await ws.send_json(msg)
            except Exception:  # noqa: BLE001 - a closing socket; it reconnects
                log.debug("couldn't ask %s for live readings", name)

    async def run(self) -> None:
        """Keep agents sending while anyone is watching."""
        if not self.enabled:
            return
        while True:
            if self.queues:
                await self.ask()
            self.kick.clear()
            try:
                await asyncio.wait_for(self.kick.wait(), RENEW_EVERY)
            except asyncio.TimeoutError:
                pass

    def publish(self, node: str, reading: dict[str, Any]) -> None:
        reading = {**reading, "received_at": time.time()}
        self.latest[node] = reading
        if not self.queues:
            return
        line = f"event: live\ndata: {json.dumps({'node': node, 'metrics': reading}, separators=(',', ':'))}\n\n"
        for q in list(self.queues):
            if q.full():
                continue  # a slow browser skips readings rather than holding memory
            q.put_nowait(line)

    def forget(self, node: str) -> None:
        self.latest.pop(node, None)

    async def stream(self, is_disconnected: Any, heartbeat: float = HEARTBEAT):
        """Server-Sent Events: the latest reading per node at once, then
        each new one, and a keep-alive comment."""
        q: asyncio.Queue = asyncio.Queue(QUEUE)
        first = not self.queues
        self.queues.add(q)
        if first:
            self.kick.set()  # ask agents now rather than at the next renewal
        try:
            for node, reading in list(self.latest.items()):
                if time.time() - reading.get("received_at", 0) < SPAN:
                    yield f"event: live\ndata: {json.dumps({'node': node, 'metrics': reading}, separators=(',', ':'))}\n\n"
            while True:
                if await is_disconnected():
                    return
                try:
                    yield await asyncio.wait_for(q.get(), heartbeat)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self.queues.discard(q)
