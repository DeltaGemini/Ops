# SPDX-License-Identifier: AGPL-3.0-or-later
"""Request guards for the web app and the agent endpoint.

- **Who is calling, behind a reverse proxy.** Only a proxy the owner lists
  in `OPS_TRUSTED_PROXIES` is believed about the client's address, scheme
  and host (`X-Forwarded-For`, `-Proto`, `-Host`). Without it every request
  comes from the proxy, so one person's failed logins would lock everyone
  out, and the session cookie wouldn't be marked Secure.
- **Body size.** Requests larger than a route's limit are refused with 413
  before they are read into memory, whether they give a length or not.
- **Cross-site requests.** A change (POST, PUT, PATCH, DELETE) made with
  the session cookie must come from the dashboard's own origin. Browsers
  say where a request comes from (`Origin`, `Sec-Fetch-Site`); SameSite=Lax
  alone treats other ports and subdomains of the same site as the same
  site.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def parse_networks(value: str) -> tuple[Network, ...]:
    """`OPS_TRUSTED_PROXIES`: addresses or networks, comma-separated."""
    out = []
    for part in value.split(","):
        part = part.strip()
        if part:
            out.append(ipaddress.ip_network(part, strict=False))
    return tuple(out)


def _ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    value = value.strip().strip('"')
    if value.startswith("[") and "]" in value:
        value = value[1:value.index("]")]
    elif value.count(":") == 1:  # IPv4 with a port
        value = value.split(":", 1)[0]
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _trusted(address: str | None, proxies: Iterable[Network]) -> bool:
    ip = _ip(address or "")
    return ip is not None and any(ip in net for net in proxies)


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for k, v in scope.get("headers") or ():
        if k == name:
            return v.decode("latin-1")
    return None


def client_address(scope: dict[str, Any], proxies: tuple[Network, ...]) -> str:
    """The caller's address. Behind trusted proxies: the nearest address in
    X-Forwarded-For that isn't one of them."""
    peer = (scope.get("client") or ("unknown", 0))[0]
    if not proxies or not _trusted(peer, proxies):
        return peer
    forwarded = _header(scope, b"x-forwarded-for")
    if not forwarded:
        return peer
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _trusted(hop, proxies):
            ip = _ip(hop)
            return str(ip) if ip else peer
    return str(_ip(hops[0]) or peer) if hops else peer


def _forwarded(scope: dict[str, Any], proxies: tuple[Network, ...], name: bytes) -> str | None:
    peer = (scope.get("client") or ("", 0))[0]
    if proxies and _trusted(peer, proxies):
        value = _header(scope, name)
        if value:
            return value.split(",", 1)[0].strip()
    return None


def scheme(scope: dict[str, Any], proxies: tuple[Network, ...]) -> str:
    proto = (_forwarded(scope, proxies, b"x-forwarded-proto") or "").lower()
    return proto if proto in ("http", "https") else scope.get("scheme", "http")


def host(scope: dict[str, Any], proxies: tuple[Network, ...]) -> str:
    return (_forwarded(scope, proxies, b"x-forwarded-host") or _header(scope, b"host") or "").lower()


class Guard:
    """ASGI middleware: body limits for every app, and for the web app the
    cross-site check."""

    def __init__(self, app: Any, *, limit: int, limits: dict[str, int] | None = None, settings: Any = None,
                 check_origin: bool = False):
        self.app = app
        self.limit = limit
        self.limits = limits or {}
        self.settings = settings
        self.check_origin = check_origin

    @property
    def proxies(self) -> tuple[Network, ...]:
        return tuple(getattr(self.settings, "trusted_proxies", ()) or ())

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        if self.check_origin and method not in SAFE_METHODS:
            reason = self.cross_site(scope)
            if reason:
                await _refuse(send, 403, reason)
                return
        limit = self.limits.get(scope.get("path", ""), self.limit)
        length = _header(scope, b"content-length")
        if length is not None:
            if not length.isdigit() or int(length) > limit:
                await _refuse(send, 413, f"The request is too large (at most {limit // 1024} KB here).")
                return
        if length is None and method not in SAFE_METHODS:
            # No length given (chunked): read it here, up to the limit, and
            # hand the app the whole body. With a length, the server already
            # refuses a body longer than it says.
            body = bytearray()
            while True:
                message = await receive()
                if message.get("type") != "http.request":
                    return  # the client went away
                body += message.get("body") or b""
                if len(body) > limit:
                    await _refuse(send, 413, f"The request is too large (at most {limit // 1024} KB here).")
                    return
                if not message.get("more_body"):
                    break
            replayed = False

            async def replay() -> dict[str, Any]:
                nonlocal replayed
                if replayed:
                    return await receive()
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            await self.app(scope, replay, send)
            return
        await self.app(scope, receive, send)

    def cross_site(self, scope: dict[str, Any]) -> str | None:
        """Why a change must be refused as cross-site, or None."""
        cookies = _header(scope, b"cookie") or ""
        auth = (_header(scope, b"authorization") or "").lower()
        if auth.startswith("bearer ") and "ops_session=" not in cookies:
            return None  # a device token: no browser involved
        origin = _header(scope, b"origin")
        if origin is not None:
            allowed = {o.lower() for o in getattr(self.settings, "allowed_origins", ()) or ()}
            if origin.lower() in allowed:
                return None
            parts = urlsplit(origin)
            if origin == "null" or not parts.netloc:
                return "Refused: the request didn't come from the dashboard."
            if parts.netloc.lower() != host(scope, self.proxies):
                return ("Refused: the request came from another site or port. If the dashboard is reached through "
                        "a reverse proxy, list it in OPS_TRUSTED_PROXIES, or the address in OPS_ALLOWED_ORIGINS.")
            return None
        site = (_header(scope, b"sec-fetch-site") or "").lower()
        if site in ("cross-site", "same-site"):
            return "Refused: the request came from another site."
        return None


async def _refuse(send: Any, code: int, detail: str) -> None:
    import json

    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": code,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
