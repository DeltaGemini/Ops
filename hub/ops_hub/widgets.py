# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service widgets.

Every discovered service with an address gets a reachability check. Known
services show more once their API key (or, for AdGuard Home and
qBittorrent before 5.2, username and password) is pasted in through the UI;
credentials are encrypted at rest and never returned by the API.

Widgets only read. qBittorrent with a username and password is the one
exception to "GET only": that API needs a session, so the hub POSTs its
login form, reads, and logs out. With an API key it sends GETs only.

The hub polls services in the background and the dashboard reads the
cache, so a slow service never slows the page.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import httpget
from .httpget import Response

log = logging.getLogger("ops.widgets")

POLL_EVERY = 60.0
CONCURRENCY = 4

Stat = dict[str, Any]


@dataclass(frozen=True)
class Field_:
    id: str
    label: str
    secret: bool = True


@dataclass(frozen=True)
class WidgetType:
    id: str
    name: str
    fields: tuple[Field_, ...]
    fetch: Callable[["Ctx"], "Result"]
    help: str = ""


@dataclass
class Result:
    status: str  # up | down | auth | error
    stats: list[Stat] = field(default_factory=list)
    version: str | None = None
    error: str | None = None
    elapsed_ms: int | None = None


@dataclass
class Ctx:
    base: str
    creds: dict[str, str]
    insecure_tls: bool = False

    def get(self, path: str, headers: dict[str, str] | None = None, basic: tuple[str, str] | None = None) -> Response:
        return httpget.get(
            urllib.parse.urljoin(self.base.rstrip("/") + "/", path.lstrip("/")),
            headers=headers,
            basic=basic,
            insecure_tls=self.insecure_tls,
        )

    def post_form(self, path: str, fields: dict[str, str], headers: dict[str, str] | None = None) -> Response:
        return httpget.post_form(
            urllib.parse.urljoin(self.base.rstrip("/") + "/", path.lstrip("/")),
            fields,
            headers=headers,
            insecure_tls=self.insecure_tls,
        )


def stat(label: str, value: Any, kind: str = "count") -> Stat:
    return {"label": label, "value": value, "kind": kind}


def _down(resp: Response) -> Result:
    return Result("down", error=resp.error or f"HTTP {resp.status}", elapsed_ms=resp.elapsed_ms)


def _auth(resp: Response) -> Result:
    return Result("auth", error="The service refused the credentials.", elapsed_ms=resp.elapsed_ms)


def reachability(ctx: Ctx) -> Result:
    resp = ctx.get("")
    if resp.status == 0 or resp.status >= 500:
        return _down(resp)
    return Result("up", elapsed_ms=resp.elapsed_ms)


def _total(resp: Response) -> int | None:
    body = resp.json()
    if isinstance(body, dict) and isinstance(body.get("totalRecords"), int):
        return body["totalRecords"]
    if isinstance(body, list):
        return len(body)
    return None


# --- Jellyfin ---------------------------------------------------------------


def jellyfin(ctx: Ctx) -> Result:
    info = ctx.get("/System/Info/Public")
    if info.status == 0 or info.status >= 500:
        return _down(info)
    body = info.json() or {}
    result = Result("up", version=body.get("Version"), elapsed_ms=info.elapsed_ms)
    key = ctx.creds.get("api_key")
    if not key:
        return result
    headers = {"Authorization": f'MediaBrowser Token="{key}"'}
    counts = ctx.get("/Items/Counts", headers)
    if counts.status in (401, 403):
        return _auth(counts)
    c = counts.json() or {}
    result.stats += [
        stat("Movies", c.get("MovieCount")),
        stat("Series", c.get("SeriesCount")),
        stat("Episodes", c.get("EpisodeCount")),
    ]
    sessions = ctx.get("/Sessions?activeWithinSeconds=600", headers)
    if sessions.ok and isinstance(sessions.json(), list):
        playing = sum(1 for s in sessions.json() if isinstance(s, dict) and s.get("NowPlayingItem"))
        result.stats.insert(0, stat("Streaming", playing, "live"))
    return result


# --- Immich -----------------------------------------------------------------


def immich(ctx: Ctx) -> Result:
    ping = ctx.get("/api/server/ping")
    if not ping.ok:
        return _down(ping)
    result = Result("up", elapsed_ms=ping.elapsed_ms)
    version = ctx.get("/api/server/version").json()
    if isinstance(version, dict) and {"major", "minor", "patch"} <= version.keys():
        result.version = f"{version['major']}.{version['minor']}.{version['patch']}"
    key = ctx.creds.get("api_key")
    if not key:
        return result
    headers = {"x-api-key": key}
    server = ctx.get("/api/server/statistics", headers)
    if server.ok and isinstance(server.json(), dict):
        s = server.json()
        result.stats += [
            stat("Photos", s.get("photos")),
            stat("Videos", s.get("videos")),
            stat("Storage", s.get("usage"), "bytes"),
        ]
        return result
    # Not an admin key: fall back to the key owner's own library.
    mine = ctx.get("/api/assets/statistics", headers)
    if mine.status in (401, 403):
        return _auth(mine)
    s = mine.json() or {}
    result.stats += [stat("Photos", s.get("images")), stat("Videos", s.get("videos"))]
    return result


# --- AdGuard Home -----------------------------------------------------------


def adguard(ctx: Ctx) -> Result:
    user, password = ctx.creds.get("username"), ctx.creds.get("password")
    if not (user and password):
        return reachability(ctx)
    basic = (user, password)
    status = ctx.get("/control/status", basic=basic)
    if status.status in (401, 403):
        return _auth(status)
    if not status.ok:
        return _down(status)
    s = status.json() or {}
    result = Result("up", version=s.get("version"), elapsed_ms=status.elapsed_ms)
    if s.get("protection_enabled") is False:
        result.stats.append(stat("Protection", "off", "warn"))
    stats = ctx.get("/control/stats", basic=basic).json() or {}
    queries = stats.get("num_dns_queries")
    blocked = stats.get("num_blocked_filtering")
    result.stats += [stat("Queries", queries), stat("Blocked", blocked)]
    if isinstance(queries, int) and queries and isinstance(blocked, int):
        result.stats.append(stat("Blocked %", round(100 * blocked / queries, 1), "percent"))
    avg = stats.get("avg_processing_time")
    if isinstance(avg, (int, float)):
        result.stats.append(stat("Latency", round(avg * 1000, 1), "ms"))
    return result


# --- qBittorrent ------------------------------------------------------------

# qBittorrent bans an address after a few failed logins (5 by default, for
# an hour). After a refused login the hub waits this long before trying the
# same credentials again, so a wrong password never gets it banned.
QBIT_RETRY_AFTER = 3600.0
_qbit_refused: dict[str, float] = {}


def _qbit_key(base: str, user: str, password: str) -> str:
    return hashlib.sha256(f"{base}\0{user}\0{password}".encode()).hexdigest()


def _count(resp: Response) -> int | None:
    body = resp.json() if resp.ok else None
    return len(body) if isinstance(body, list) else None


def _qbit_read(ctx: Ctx, headers: dict[str, str], elapsed_ms: int | None) -> Result:
    version = ctx.get("/api/v2/app/version", headers)
    if version.status in (401, 403):
        return _auth(version)
    if version.status == 0 or version.status >= 500:
        return _down(version)
    text = version.body.decode("utf-8", "replace").strip()[:40] if version.ok else ""
    result = Result("up", version=text or None, elapsed_ms=elapsed_ms if elapsed_ms is not None else version.elapsed_ms)
    info = ctx.get("/api/v2/transfer/info", headers).json() or {}
    result.stats += [stat("Down", info.get("dl_info_speed"), "rate"), stat("Up", info.get("up_info_speed"), "rate")]
    result.stats.append(stat("Downloading", _count(ctx.get("/api/v2/torrents/info?filter=downloading", headers))))
    stalled = _count(ctx.get("/api/v2/torrents/info?filter=stalled_downloading", headers))
    if stalled:
        result.stats.append(stat("Stalled", stalled, "warn"))
    errored = _count(ctx.get("/api/v2/torrents/info?filter=errored", headers))
    if errored:
        result.stats.append(stat("Errors", errored, "warn"))
    connection = info.get("connection_status")
    if connection in ("firewalled", "disconnected"):
        result.stats.append(stat("Connection", connection, "warn"))
    return result


def qbittorrent(ctx: Ctx, now: float | None = None) -> Result:
    """qBittorrent 5.2 and later take an API key (sent as
    "Authorization: Bearer", the only form qBittorrent reads; no session
    needed). Older ones, or a username and password, use a login
    session: POST the login form, read, POST a logout."""
    key = ctx.creds.get("api_key")
    if key:
        return _qbit_read(ctx, {"Authorization": f"Bearer {key}"}, None)
    user, password = ctx.creds.get("username"), ctx.creds.get("password")
    if not (user and password):
        return reachability(ctx)
    now = time.time() if now is None else now
    refused_key = _qbit_key(ctx.base, user, password)
    refused = _qbit_refused.get(refused_key)
    if refused is not None and now - refused < QBIT_RETRY_AFTER:
        return Result("auth", error="qBittorrent refused the username or password. Ops tries again within an hour, "
                                    "or when you save new ones.")
    login = ctx.post_form("/api/v2/auth/login", {"username": user, "password": password})
    if login.status == 0 or login.status >= 500 or login.status == 404:
        return _down(login)
    # Refused: 401 from qBittorrent 5.2 on, HTTP 200 with "Fails." before.
    # A banned address gets 403. Accepted: 200, with "Ok." before 5.2 and
    # an empty body since.
    if login.status in (401, 403) or not login.ok or login.body.strip() == b"Fails.":
        _qbit_refused[refused_key] = now
        if login.status == 403:
            return Result("auth", error="qBittorrent has banned the hub's address after failed logins. "
                                        "It lifts the ban by itself (after an hour by default).",
                          elapsed_ms=login.elapsed_ms)
        return _auth(login)
    _qbit_refused.pop(refused_key, None)
    session = next((c for c in login.cookies if "=" in c), None)
    headers = {"Cookie": session} if session else {}
    try:
        return _qbit_read(ctx, headers, login.elapsed_ms)
    finally:
        if session:
            ctx.post_form("/api/v2/auth/logout", {}, headers)


# --- the *arr apps ----------------------------------------------------------


def arr(api: str, missing: bool = True, indexers: bool = False) -> Callable[[Ctx], Result]:
    def fetch(ctx: Ctx) -> Result:
        key = ctx.creds.get("api_key")
        if not key:
            ping = ctx.get("/ping")
            if ping.ok:
                return Result("up", elapsed_ms=ping.elapsed_ms)
            return reachability(ctx)
        headers = {"X-Api-Key": key}
        status = ctx.get(f"/api/{api}/system/status", headers)
        if status.status in (401, 403):
            return _auth(status)
        if not status.ok:
            return _down(status)
        result = Result("up", version=(status.json() or {}).get("version"), elapsed_ms=status.elapsed_ms)
        if indexers:
            result.stats.append(stat("Indexers", _total(ctx.get(f"/api/{api}/indexer", headers))))
        else:
            result.stats.append(stat("Queue", _total(ctx.get(f"/api/{api}/queue?pageSize=1", headers))))
        if missing:
            result.stats.append(stat("Missing", _total(ctx.get(f"/api/{api}/wanted/missing?pageSize=1", headers))))
        health = ctx.get(f"/api/{api}/health", headers).json()
        if isinstance(health, list) and health:
            result.stats.append(stat("Health issues", len(health), "warn"))
        return result

    return fetch


API_KEY = (Field_("api_key", "API key"),)
_ARR_HELP = "Settings → General → Security → API Key"

TYPES: dict[str, WidgetType] = {
    t.id: t
    for t in [
        WidgetType("jellyfin", "Jellyfin", API_KEY, jellyfin, "Dashboard → API Keys → +"),
        WidgetType("immich", "Immich", API_KEY, immich, "Account Settings → API Keys (an admin key shows server totals)"),
        WidgetType(
            "adguardhome",
            "AdGuard Home",
            (Field_("username", "Username", secret=False), Field_("password", "Password")),
            adguard,
            "The login you use for AdGuard Home's web interface",
        ),
        WidgetType(
            "qbittorrent",
            "qBittorrent",
            (Field_("api_key", "API key (qBittorrent 5.2 or later)"), Field_("username", "Username", secret=False),
             Field_("password", "Password")),
            qbittorrent,
            "Tools → Options → Web UI → API Key (Generate API key) in qBittorrent 5.2 or later; with an older one, "
            "leave the key empty and enter the Web UI's username and password instead",
        ),
        WidgetType("sonarr", "Sonarr", API_KEY, arr("v3"), _ARR_HELP),
        WidgetType("radarr", "Radarr", API_KEY, arr("v3"), _ARR_HELP),
        WidgetType("lidarr", "Lidarr", API_KEY, arr("v1"), _ARR_HELP),
        WidgetType("readarr", "Readarr", API_KEY, arr("v1"), _ARR_HELP),
        WidgetType("prowlarr", "Prowlarr", API_KEY, arr("v1", missing=False, indexers=True), _ARR_HELP),
    ]
}


def describe_types() -> list[dict[str, Any]]:
    return [
        {
            "id": t.id,
            "name": t.name,
            "help": t.help,
            "fields": [{"id": f.id, "label": f.label, "secret": f.secret} for f in t.fields],
        }
        for t in TYPES.values()
    ]


def run(type_id: str | None, base: str, creds: dict[str, str], insecure_tls: bool = False) -> Result:
    ctx = Ctx(base, creds, insecure_tls)
    fetch = TYPES[type_id].fetch if type_id in TYPES else reachability
    try:
        return fetch(ctx)
    except Exception as exc:  # noqa: BLE001 - a broken service must not break polling
        log.warning("widget check for %s failed: %s", type_id or "service", type(exc).__name__)
        return Result("error", error="Unexpected response from the service.")


# --- polling ----------------------------------------------------------------


@dataclass
class Target:
    item: str
    type_id: str | None
    base: str
    creds: dict[str, str]
    insecure_tls: bool


def _same_host(url: str, address: str | None) -> bool:
    import urllib.parse

    if not address:
        return False
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return False
    return bool(host) and host.lower() == address.strip("[]").lower()


class WidgetPoller:
    def __init__(self, state: Any):
        self.state = state
        self.cache: dict[str, dict[str, Any]] = {}

    def targets(self) -> list[Target]:
        from .dashboard import build_nodes

        layout = self.state.db.get_setting("layout") or {}
        overrides = layout.get("overrides") or {}
        configs = self.state.db.widget_configs()
        out = []
        for node in build_nodes(self.state, with_widgets=False):
            if not node["online"]:
                continue
            for c in node["containers"]:
                if c.get("state") != "running":
                    continue
                cfg = configs.get(c["key"], {})
                base = cfg.get("url") or (overrides.get(c["key"]) or {}).get("url") or c.get("url")
                if not base:
                    continue
                creds = self.state.secrets.open(cfg["secret"]) if cfg.get("secret") else {}
                if creds and not cfg.get("url") and not (overrides.get(c["key"]) or {}).get("url") \
                        and not _same_host(base, node.get("address")):
                    # The address came from the container's own ops.url label
                    # and points away from its node: don't send it the saved
                    # credentials unless the owner sets the address.
                    self.cache[c["key"]] = {
                        "status": "error", "stats": None, "version": None,
                        "error": "its ops.url label points to another host; set the widget's address in Edit layout "
                                 "to send it the saved credentials",
                        "elapsed_ms": None, "checked_at": time.time(),
                    }
                    continue
                if creds is None:
                    # Typically a standby started with a different widget key
                    # file from the primary's.
                    self.cache[c["key"]] = {
                        "status": "error",
                        "stats": None,
                        "version": None,
                        "error": "saved API key can't be decrypted on this hub (widget key file differs)",
                        "elapsed_ms": None,
                        "checked_at": time.time(),
                    }
                    continue
                service = (c.get("service") or {}).get("id")
                out.append(Target(c["key"], service if service in TYPES else None, base, creds or {}, bool(cfg.get("insecure_tls"))))
        return out

    async def check(self, t: Target) -> None:
        r = await asyncio.to_thread(run, t.type_id, t.base, t.creds, t.insecure_tls)
        self.cache[t.item] = {
            "status": r.status,
            "stats": r.stats,
            "version": r.version,
            "error": r.error,
            "elapsed_ms": r.elapsed_ms,
            "checked_at": time.time(),
        }

    async def poll_once(self, only: str | None = None) -> None:
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(t: Target) -> None:
            async with sem:
                await self.check(t)

        targets = [t for t in self.targets() if only is None or t.item == only]
        await asyncio.gather(*(one(t) for t in targets))

    async def run(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception:  # noqa: BLE001
                log.exception("widget polling failed")
            await asyncio.sleep(POLL_EVERY)
