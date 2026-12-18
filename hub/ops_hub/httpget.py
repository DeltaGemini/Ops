# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small, careful HTTP GET for service widgets (and a form POST, used
only to log in to and out of services that need a session, such as
qBittorrent).

Uses the standard library only. Redirects are not followed (a redirect
still proves the service is up), proxies from the environment are ignored
because services are on the local network, and bodies are capped.
"""

from __future__ import annotations

import base64
import http.client
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

MAX_BODY = 2 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def _opener(insecure_tls: bool) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_NoRedirect, urllib.request.ProxyHandler({})]
    if insecure_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


@dataclass
class Response:
    status: int  # 0 when the service could not be reached
    body: bytes
    elapsed_ms: int
    error: str | None = None
    # "name=value" of each cookie the reply sets (attributes dropped).
    cookies: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


def get(
    url: str,
    headers: dict[str, str] | None = None,
    basic: tuple[str, str] | None = None,
    insecure_tls: bool = False,
    timeout: float = 5.0,
    max_body: int = MAX_BODY,
) -> Response:
    """GET url. Never raises for network or HTTP errors; inspect status."""
    return _send("GET", url, None, headers, basic, insecure_tls, timeout, max_body)


def post_form(
    url: str,
    fields: dict[str, str],
    headers: dict[str, str] | None = None,
    insecure_tls: bool = False,
    timeout: float = 5.0,
) -> Response:
    """POST url-encoded fields, for a session login or logout. Never raises
    for network or HTTP errors; inspect status."""
    data = urllib.parse.urlencode(fields).encode()
    hdrs = {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})}
    return _send("POST", url, data, hdrs, None, insecure_tls, timeout)


def _send(
    method: str,
    url: str,
    data: bytes | None,
    headers: dict[str, str] | None,
    basic: tuple[str, str] | None,
    insecure_tls: bool,
    timeout: float,
    max_body: int = MAX_BODY,
) -> Response:
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": "application/json", **(headers or {})})
    if basic:
        token = base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode("ascii")
        req.add_header("Authorization", f"Basic {token}")
    start = time.monotonic()
    cookies: tuple[str, ...] = ()
    try:
        with _opener(insecure_tls).open(req, timeout=timeout) as resp:
            body = resp.read(max_body)
            status = resp.status
            cookies = tuple(c.split(";", 1)[0].strip() for c in resp.headers.get_all("Set-Cookie") or [])
    except urllib.error.HTTPError as exc:
        status, body = exc.code, b""
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return Response(0, b"", int((time.monotonic() - start) * 1000), _describe(reason))
    return Response(status, body, int((time.monotonic() - start) * 1000), cookies=cookies)


def _describe(reason: object) -> str:
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "TLS certificate not trusted"
    if isinstance(reason, TimeoutError) or "timed out" in str(reason):
        return "timed out"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    return "unreachable"
