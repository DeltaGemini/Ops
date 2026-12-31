# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background checks: node and hub outages, temperature, container and
disk space alerts, and history upkeep.

Every hub hears from every agent, so each records node outages as it sees
them. Alerts come from the primary. The two hubs also watch each other: the
primary notices when the standby stops checking in, and the standby notices
when it can no longer reach the primary. While the primary is unreachable,
the standby sends the alerts instead, since nobody else can. Hub outages
are recorded under the name "hub:NAME".
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from . import audit
from .containerwatch import ContainerWatch, Event
from .diskwatch import DiskWatch
from .metrics import maintain, primary_temp, temp_max
from .replication import peer_timeout
from .state import HubState

log = logging.getLogger("ops.monitor")

TICK = 10.0
MAINTAIN_EVERY = 300.0
FORECAST_EVERY = 3600.0
# While the window for automatic updates is open, look for some this often.
AUTO_UPDATE_EVERY = 600.0
# {node: until}: nodes whose alerts are paused (see routes/nodes.py).
SNOOZE_SETTING = "snoozed_nodes"


def snoozed_until(db: Any, node: str, now: float | None = None) -> float | None:
    until = (db.get_setting(SNOOZE_SETTING) or {}).get(node)
    now = time.time() if now is None else now
    return until if isinstance(until, (int, float)) and until > now else None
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
    last_forecast: float = 0.0
    hot: set[str] = field(default_factory=set)
    containers: ContainerWatch = field(default_factory=ContainerWatch)
    disks: DiskWatch = field(default_factory=DiskWatch)
    last_auto_update: float = 0.0
    auto_task: asyncio.Task | None = None

    def sends_alerts(self, now: float | None = None) -> bool:
        """The primary always; a standby only while the primary is unreachable."""
        rep = self.state.replicator
        return self.state.writable or (rep is not None and not rep.reachable(now))

    async def alert(self, title: str, message: str, priority: str, tags: list[str], from_standby: bool = False,
                    kind: str | None = None, node: str | None = None) -> None:
        if not from_standby and not self.sends_alerts():
            return
        if node is not None and snoozed_until(self.state.db, node):
            log.info("alert for %s not sent (snoozed): %s", node, title)
            return
        await self.state.notifier.send(title, message, priority, tags, kind=kind)

    async def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        # The configured primary watches its standbys' check-ins; the
        # standby watches whether it can reach the primary (also while it is
        # in control after a takeover).
        if self.state.replicator is None:
            await self.check_peers(now)
        else:
            await self.check_primary(now)
        await self.check_outages(now)
        await self.check_temperatures()
        await self.check_containers(now)
        await self.check_disks(now)
        if self.state.writable:
            if self.state.hostchecks is not None:
                self.state.hostchecks.tick(now)
            if self.state.tailscale is not None:
                self.state.tailscale.tick(now)
            await self.check_findings(now)
            from . import digest  # digest imports dashboard, which imports this module

            await digest.tick(self.state, now)
            self.check_auto_updates(now)
        backups = self.state.backups
        if backups is not None and backups.due(now):
            await asyncio.to_thread(backups.run, now)
        if now - self.last_maintained >= MAINTAIN_EVERY:
            await asyncio.to_thread(maintain, self.state.db, now)
            self.last_maintained = now
        if now - self.last_forecast >= FORECAST_EVERY:
            from . import forecast

            self.state.forecasts = await asyncio.to_thread(forecast.all_nodes, self.state.db, now)
            self.last_forecast = now

    def check_auto_updates(self, now: float) -> None:
        """Look every ten minutes, not only after an update check: a waiting
        period ends, a scan finishes or the time window opens in between.
        Outside the window this only alerts about what needs the owner."""
        if now - self.last_auto_update < AUTO_UPDATE_EVERY or (self.auto_task and not self.auto_task.done()):
            return
        from . import policies, safety

        if not policies.get_policies(self.state.db) and not safety.scanning(self.state.db):
            return
        self.last_auto_update = now
        self.auto_task = asyncio.get_running_loop().create_task(policies.run_automatic(self.state, now))

    async def check_findings(self, now: float) -> None:
        """Alert about new security findings (not accepted, medium or worse)."""
        fresh = await asyncio.to_thread(audit.new_findings, self.state, now)
        if not fresh:
            return
        worst = fresh[0]["severity"]
        lines = [f"{f['title']}: {f['container'] + ' on ' if f['container'] else ''}{self.state.db.node_label(f['node'])}" for f in fresh[:5]]
        if len(fresh) > 5:
            lines.append(f"and {len(fresh) - 5} more")
        await self.alert(
            f"{len(fresh)} new security finding{'s' if len(fresh) != 1 else ''}",
            "\n".join(lines) + "\nSee the Alerts page; accept a finding to stop alerts about it.",
            "high" if worst in ("critical", "high") else "default",
            ["shield"],
            kind="findings",
        )

    async def check_peers(self, now: float) -> None:
        """Primary: a standby that stops checking in is down."""
        db, settings = self.state.db, self.state.settings
        if now - self.started_at < settings.offline_after + RECONNECT_ALLOWANCE:
            return
        open_ = db.open_outages()
        for peer in db.list_peers():
            if peer["last_seen"] is None:
                continue  # never checked in yet: nothing to miss
            name = f"hub:{peer['name']}"
            interval = peer["info"].get("interval") or 60
            online = now - peer["last_seen"] < peer_timeout(interval, settings.offline_after)
            current = open_.get(name)
            if not online and current is None:
                db.open_outage(name, peer["last_seen"])
                log.warning("standby hub %s stopped checking in (last %s ago)", peer["name"], duration(now - peer["last_seen"]))
                await self.alert(
                    f"Standby hub {peer['name']} is offline",
                    f"No check-in for {duration(now - peer['last_seen'])}.",
                    "default",
                    ["orange_circle"],
                    kind="hubs",
                )
            elif online and current is not None:
                db.close_outage(current["id"], now)
                lasted = duration(now - current["started_at"])
                log.info("standby hub %s is back after %s", peer["name"], lasted)
                await self.alert(f"Standby hub {peer['name']} is back", f"Offline for {lasted}.", "low", ["green_circle"],
                                 kind="hubs")

    async def check_primary(self, now: float) -> None:
        """Standby: record (and alert) when the primary can't be reached."""
        rep, db = self.state.replicator, self.state.db
        if rep is None:
            return
        name = f"hub:{rep.primary_name or 'primary'}"
        current = next((o for n, o in db.open_outages().items() if n.startswith("hub:")), None)
        reachable = rep.reachable(now)
        if not reachable and current is None:
            since = rep.last_ok or rep.started_at
            db.open_outage(name, since)
            log.warning("primary hub unreachable for %s: %s", duration(now - since), rep.error)
            await self.alert(
                f"Primary hub {rep.primary_name or ''} is unreachable".replace("  ", " "),
                f"No contact for {duration(now - since)}. "
                + ("This hub is in control after a takeover." if self.state.writable else
                   "The standby still shows live data and sends alerts; changes wait until the primary is back, "
                   "or until you take over on the standby.")
                + (f" Last error: {rep.error}" if rep.error else ""),
                "high",
                ["red_circle"],
                from_standby=True,
                kind="hubs",
            )
        elif reachable and current is not None and rep.last_ok and rep.last_ok > current["started_at"]:
            db.close_outage(current["id"], now)
            lasted = duration(now - current["started_at"])
            log.info("primary hub reachable again after %s", lasted)
            await self.alert(
                f"Primary hub {rep.primary_name or ''} is back".replace("  ", " "),
                f"Unreachable for {lasted}.",
                "default",
                ["green_circle"],
                from_standby=True,
                kind="hubs",
            )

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
                    f"{db.node_label(node.name)} is offline",
                    f"No contact for {duration(now - node.last_seen)}.",
                    "high",
                    ["red_circle"],
                    kind="nodes",
                    node=node.name,
                )
            elif online and current is not None:
                db.close_outage(current["id"], now)
                lasted = duration(now - current["started_at"])
                log.info("node %s is back after %s", node.name, lasted)
                await self.alert(f"{db.node_label(node.name)} is back", f"Offline for {lasted}.", "default", ["green_circle"],
                                 kind="nodes", node=node.name)

    async def check_containers(self, now: float) -> None:
        """Alert when a container turns unhealthy, keeps restarting or stops
        with an error. Offline nodes are skipped (their lists are old) and
        start afresh when they're back."""
        for node in self.state.db.list_nodes():
            if not self.state.is_online(node.name, node.last_seen, now):
                self.containers.forget_node(node.name)
                continue
            for e in self.containers.step(node.name, (node.snapshot or {}).get("containers") or [], now):
                await self.container_alert(e)

    async def container_alert(self, e: Event) -> None:
        where = f"{e.container} on {self.state.db.node_label(e.node)}"
        if e.kind == "unhealthy":
            title, priority, tags = f"{where} is unhealthy", "high", ["warning"]
        elif e.kind == "healthy_again":
            title, priority, tags = f"{where} is healthy again", "low", ["green_circle"]
        elif e.kind == "restart_loop":
            title, priority, tags = f"{where} keeps restarting", "high", ["repeat"]
        else:
            title, priority, tags = f"{where} {e.detail.split(',')[0]}", "high", ["red_circle"]
        log.warning("container alert: %s (%s)", title, e.detail)
        await self.alert(title, e.detail or "See the dashboard.", priority, tags, kind="containers", node=e.node)

    async def check_disks(self, now: float) -> None:
        """Alert when a disk is nearly full, critically full or filling up
        fast. Offline nodes are skipped: their disk lists are old."""
        for node in self.state.db.list_nodes():
            if not self.state.is_online(node.name, node.last_seen, now):
                continue
            for e in self.disks.step(node, self.state.forecasts.get(node.name), self.state.db.node_label(node.name)):
                log.warning("disk alert: %s", e.title)
                priority = "high" if e.kind in ("critical", "fast") else "default"
                await self.alert(e.title, e.detail, priority, ["floppy_disk"], kind="disks", node=e.node)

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
                    f"{self.state.db.node_label(node.name)} is running hot",
                    f"{sensor['label']}: {value:.0f} °C (maximum {limit:.0f} °C).",
                    "high",
                    ["thermometer"],
                    kind="hot",
                    node=node.name,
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
