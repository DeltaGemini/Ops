# SPDX-License-Identifier: AGPL-3.0-or-later
"""Container health alerts: unhealthy, restarting over and over, or stopped
with an error.

Works from the container list each agent already reports (Docker's state and
status text), so it needs no extra access on the nodes. Containers are
tracked by name, since an update recreates a container under a new ID. What
is tracked lives in memory only: after a hub restart the first look at each
container is a baseline, so a restart never sends a burst of old news.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# A container has to stay unhealthy this long before it counts, so a
# health check that fails once while the app is busy stays quiet.
UNHEALTHY_AFTER = 120.0
# Restarting this many times within the window counts as a restart loop...
RESTARTS_FOR_LOOP = 2
RESTART_WINDOW = 600.0
# ...and so does being seen restarting for this long without a break.
RESTARTING_FOR = 60.0
# After a restart loop alert, another one waits until the container has
# run without restarting for this long.
RESTART_REARM = 1800.0

# Exit codes that mean "asked to stop": 0 (finished), 130 (Ctrl-C) and 143
# (SIGTERM, what `docker stop` sends).
CLEAN_EXITS = frozenset({0, 130, 143})

_EXIT = re.compile(r"^Exited \((-?\d+)\)", re.IGNORECASE)


def exit_code(status: str) -> int | None:
    m = _EXIT.match(status or "")
    return int(m.group(1)) if m else None


def exit_meaning(code: int) -> str:
    if code == 137:
        return "killed (out of memory, or a forced stop)"
    if code == 139:
        return "crashed (segmentation fault)"
    if code in (126, 127):
        return "couldn't start its command"
    return "stopped with an error"


def is_unhealthy(c: dict[str, Any]) -> bool:
    return "(unhealthy)" in (c.get("status") or "").lower()


def is_restarting(c: dict[str, Any]) -> bool:
    return (c.get("state") or "").lower() == "restarting"


@dataclass
class _Seen:
    state: str
    unhealthy_since: float | None = None
    unhealthy_sent: bool = False
    restarts: list[float] = field(default_factory=list)
    restarting_since: float | None = None
    loop_sent_at: float | None = None
    last_restart: float | None = None


@dataclass
class Event:
    node: str
    container: str
    # "unhealthy", "healthy_again", "restart_loop" or "crashed"
    kind: str
    detail: str = ""


@dataclass
class ContainerWatch:
    seen: dict[tuple[str, str], _Seen] = field(default_factory=dict)

    def forget_node(self, node: str) -> None:
        for key in [k for k in self.seen if k[0] == node]:
            del self.seen[key]

    def step(self, node: str, containers: list[dict[str, Any]], now: float) -> list[Event]:
        """Look at one node's current container list; returns what changed."""
        events: list[Event] = []
        names = set()
        for c in containers:
            name = c.get("name") or ""
            if not name:
                continue
            names.add(name)
            state = (c.get("state") or "").lower()
            key = (node, name)
            prev = self.seen.get(key)
            if prev is None:
                prev = self.seen[key] = _Seen(state=state)
                if is_unhealthy(c):
                    prev.unhealthy_since = now
                if is_restarting(c):
                    prev.restarting_since = now
                continue
            events += self._health(prev, node, name, c, now)
            events += self._restarts(prev, node, name, state, now)
            if prev.state in ("running", "restarting") and state == "exited":
                code = exit_code(c.get("status") or "")
                if code is not None and code not in CLEAN_EXITS:
                    events.append(Event(node, name, "crashed", f"{exit_meaning(code)}, exit code {code}"))
            prev.state = state
        for key in [k for k in self.seen if k[0] == node and k[1] not in names]:
            del self.seen[key]  # removed (or renamed): nothing more to say
        return events

    def _health(self, s: _Seen, node: str, name: str, c: dict[str, Any], now: float) -> list[Event]:
        if is_unhealthy(c):
            if s.unhealthy_since is None:
                s.unhealthy_since = now
            if not s.unhealthy_sent and now - s.unhealthy_since >= UNHEALTHY_AFTER:
                s.unhealthy_sent = True
                return [Event(node, name, "unhealthy", "Its health check has failed for a few minutes.")]
            return []
        was_sent = s.unhealthy_sent
        s.unhealthy_since, s.unhealthy_sent = None, False
        # Only a container that is up and healthy again gets an all-clear.
        if was_sent and (c.get("state") or "").lower() == "running":
            return [Event(node, name, "healthy_again")]
        return []

    def _restarts(self, s: _Seen, node: str, name: str, state: str, now: float) -> list[Event]:
        if state == "restarting":
            if s.state != "restarting":
                s.restarts.append(now)
                s.last_restart = now
            if s.restarting_since is None:
                s.restarting_since = now
        else:
            s.restarting_since = None
        s.restarts = [t for t in s.restarts if now - t <= RESTART_WINDOW]
        if s.loop_sent_at is not None:
            if s.last_restart is not None and now - s.last_restart < RESTART_REARM:
                return []
            s.loop_sent_at = None
        looping = len(s.restarts) >= RESTARTS_FOR_LOOP or (
            s.restarting_since is not None and now - s.restarting_since >= RESTARTING_FOR
        )
        if looping:
            s.loop_sent_at = now
            n = len(s.restarts)
            return [Event(node, name, "restart_loop",
                          f"Restarted {n} times in {int(RESTART_WINDOW // 60)} min." if n >= 2 else
                          "Docker keeps trying to start it.")]
        return []


def live_problems(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Containers that are unhealthy or restarting right now, for the
    Alerts page and the header badge. Offline nodes are left out: their
    lists are old."""
    out = []
    for n in nodes:
        if not n.get("online"):
            continue
        for c in n.get("containers") or []:
            if is_restarting(c):
                out.append({"kind": "container", "severity": "warning", "node": n["name"],
                            "container": c.get("name") or "", "problem": "restarting"})
            elif is_unhealthy(c):
                out.append({"kind": "container", "severity": "warning", "node": n["name"],
                            "container": c.get("name") or "", "problem": "unhealthy"})
    return out
