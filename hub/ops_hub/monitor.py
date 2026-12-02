# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background checks: node outages, temperature alerts and history upkeep.

Only a primary hub sends alerts. Outages are recorded on any hub, so the
history is complete whichever hub you look at.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .metrics import maintain, primary_temp, temp_max
from .state import HubState

log = logging.getLogger("ops.monitor")

TICK = 10.0
MAINTAIN_EVERY = 300.0
TEMP_ALERT_AT = 0.95  # of the temperature maximum
TEMP_CLEAR_AT = 0.90
# Agents retry with a backoff of up to 60 s, so after the hub itself was down
# they need that long on top of the normal offline threshold to reconnect.
RECONNECT_ALLOWANCE = 60.0


def duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 90:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes} min"
    return f"{hours // 24} d {hours % 24} h"


@dataclass
class Monitor:
    state: HubState
    started_at: float = field(default_factory=time.time)
    last_maintained: float = 0.0
    hot: set[str] = field(default_factory=set)

    async def alert(self, title: str, message: str, priority: str, tags: list[str]) -> None:
        if not self.state.settings.writable:
            return
        await self.state.notifier.send(title, message, priority, tags)

    async def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        await self.check_outages(now)
        await self.check_temperatures()
        if now - self.last_maintained >= MAINTAIN_EVERY:
            await asyncio.to_thread(maintain, self.state.db, now)
            self.last_maintained = now

    async def check_outages(self, now: float) -> None:
        db, settings = self.state.db, self.state.settings
        # After the hub itself was down, give agents time to reconnect before
        # calling anything an outage.
        if now - self.started_at < settings.offline_after + RECONNECT_ALLOWANCE:
            return
        open_ = db.open_outages()
        for node in db.list_nodes():
            online = self.state.is_online(node.name, node.last_seen, now)
            current = open_.get(node.name)
            if not online and current is None and node.last_seen is not None:
                db.open_outage(node.name, node.last_seen)
                log.warning("node %s is offline (last seen %s ago)", node.name, duration(now - node.last_seen))
                await self.alert(
                    f"{node.name} is offline",
                    f"No contact for {duration(now - node.last_seen)}.",
                    "high",
                    ["red_circle"],
                )
            elif online and current is not None:
                db.close_outage(current["id"], now)
                lasted = duration(now - current["started_at"])
                log.info("node %s is back after %s", node.name, lasted)
                await self.alert(f"{node.name} is back", f"Offline for {lasted}.", "default", ["green_circle"])

    async def check_temperatures(self) -> None:
        for node in self.state.db.list_nodes():
            sensor = primary_temp(node)
            if sensor is None:
                continue
            limit, _ = temp_max(node, sensor)
            value = float(sensor["value"])
            if node.name not in self.hot and value >= limit * TEMP_ALERT_AT:
                self.hot.add(node.name)
                await self.alert(
                    f"{node.name} is running hot",
                    f"{sensor['label']}: {value:.0f} °C (maximum {limit:.0f} °C).",
                    "high",
                    ["thermometer"],
                )
            elif node.name in self.hot and value < limit * TEMP_CLEAR_AT:
                self.hot.discard(node.name)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - keep monitoring whatever happens
                log.exception("monitor check failed")
            await asyncio.sleep(TICK)
