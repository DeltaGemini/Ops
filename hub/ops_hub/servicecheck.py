# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service checks: does each container's web address still answer?

A container can be running while the app inside has hung or lost its
database. Once a minute the hub sends one GET to the address each running
container's tile opens (the owner's own URL for the tile if set, otherwise
the one Ops worked out), and keeps the answer and how long it took. Nothing
is sent but the request itself: no credentials, no cookies, redirects not
followed, at most a few kilobytes read. Results live in memory only.

An address only counts once it has answered: Ops guesses some addresses
from published ports (a database port, say), and those never answer HTTP.
A service that answered before and then fails three checks in a row is
"not answering", with an alert; another when it answers again.

Turn it off with OPS_SERVICE_CHECKS=off.
"""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import httpget

log = logging.getLogger("ops.services")

EVERY = 60.0
TIMEOUT = 5.0
WORKERS = 4
FAILS_FOR_DOWN = 3
MAX_BODY = 4096


def answered(r: httpget.Response) -> bool:
    """Any HTTP answer short of a server error means the app is up: 401 and
    403 are an app asking for a login, 404 an app without that page."""
    return 100 <= r.status < 500


@dataclass
class Result:
    url: str
    node: str
    name: str
    ok: bool = False
    status: int = 0
    ms: int = 0
    error: str | None = None
    checked_at: float = 0.0
    ever_ok: bool = False
    fails: int = 0
    down_since: float | None = None

    def view(self) -> dict[str, Any]:
        return {"ok": self.down_since is None, "status": self.status, "ms": self.ms, "error": self.error,
                "checked_at": self.checked_at, "down_since": self.down_since}


@dataclass
class Change:
    key: str
    node: str
    name: str
    url: str
    up: bool
    detail: str = ""


def targets(state: Any) -> list[tuple[str, str, str, str]]:
    """(tile key, node, container name, url) for every running container
    with an address, on nodes that are online."""
    from .dashboard import build_nodes, saved_layout

    overrides = saved_layout(state).get("overrides") or {}
    out = []
    for n in build_nodes(state, with_widgets=False):
        if not n.get("online"):
            continue
        for c in n.get("containers") or []:
            if c.get("state") != "running":
                continue
            key = c.get("key") or ""
            url = (overrides.get(key) or {}).get("url") or c.get("url")
            if not url or urlsplit(url).scheme not in ("http", "https"):
                continue
            out.append((key, n["name"], c.get("name") or "", url))
    return out


def probe(url: str) -> httpget.Response:
    # Many home services use a self-signed certificate; this only checks
    # that something answers and sends nothing secret, so it isn't verified.
    return httpget.get(url, headers={"Accept": "*/*"}, insecure_tls=True, timeout=TIMEOUT, max_body=MAX_BODY)


@dataclass
class ServiceChecks:
    state: Any
    enabled: bool = True
    results: dict[str, Result] = field(default_factory=dict)
    probe: Any = probe

    def view(self) -> dict[str, dict[str, Any]]:
        """{tile key: result} for addresses that have answered at least once."""
        return {k: r.view() for k, r in self.results.items() if r.ever_ok}

    def apply(self, key: str, node: str, name: str, url: str, r: httpget.Response, now: float) -> Change | None:
        res = self.results.get(key)
        if res is None or res.url != url:
            res = self.results[key] = Result(url=url, node=node, name=name)
        res.ok, res.status, res.ms, res.error, res.checked_at = answered(r), r.status, r.elapsed_ms, r.error, now
        if res.ok:
            res.ever_ok, res.fails = True, 0
            if res.down_since is not None:
                lasted = now - res.down_since
                res.down_since = None
                return Change(key, node, name, url, True, f"Not answering for {int(lasted // 60) or 1} min.")
            return None
        res.fails += 1
        if res.ever_ok and res.down_since is None and res.fails >= FAILS_FOR_DOWN:
            res.down_since = now
            why = f"HTTP {r.status}" if r.status else (r.error or "no answer")
            return Change(key, node, name, url, False, f"{url} gave {why} three times in a row.")
        return None

    def check(self, now: float | None = None) -> list[Change]:
        """Probe every target once (in a few threads); returns what changed."""
        now = time.time() if now is None else now
        items = targets(self.state)
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            answers = list(pool.map(lambda t: self.probe(t[3]), items))
        live = {t[0] for t in items}
        for key in [k for k in self.results if k not in live]:
            del self.results[key]  # stopped, removed or offline: start afresh
        changes = []
        for (key, node, name, url), r in zip(items, answers, strict=True):
            change = self.apply(key, node, name, url, r, now)
            if change is not None:
                changes.append(change)
        return changes

    async def run(self, monitor: Any) -> None:
        if not self.enabled:
            return
        while True:
            try:
                for ch in await asyncio.to_thread(self.check):
                    where = f"{ch.name} on {self.state.db.node_label(ch.node)}"
                    if ch.up:
                        await monitor.alert(f"{where} answers again", ch.detail, "default", ["green_circle"],
                                            kind="services", node=ch.node)
                    else:
                        log.warning("%s is not answering: %s", where, ch.detail)
                        await monitor.alert(f"{where} isn't answering", ch.detail, "high", ["warning"],
                                            kind="services", node=ch.node)
            except Exception:  # noqa: BLE001 - keep checking whatever happens
                log.exception("service checks failed")
            await asyncio.sleep(EVERY)
