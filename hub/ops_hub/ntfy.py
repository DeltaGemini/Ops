# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alerts through a self-hosted ntfy server.

Configured with OPS_NTFY_URL (server), OPS_NTFY_TOPIC and, if the server
needs one, OPS_NTFY_TOKEN_FILE. The token is read from its file for each
message and never logged.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("ops.ntfy")

PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class Notifier:
    url: str | None = None
    topic: str | None = None
    token_file: Path | None = None

    @property
    def configured(self) -> bool:
        return bool(self.url and self.topic)

    @property
    def server(self) -> str | None:
        """The server's host name, safe to show in the UI (the topic is not)."""
        return urllib.parse.urlsplit(self.url).hostname if self.url else None

    def _token(self) -> str | None:
        if not self.token_file:
            return None
        try:
            return self.token_file.read_text().strip() or None
        except OSError:
            log.warning("OPS_NTFY_TOKEN_FILE can't be read; sending without a token")
            return None

    def send_sync(self, title: str, message: str, priority: str = "default", tags: list[str] | None = None) -> bool:
        if not self.configured:
            return False
        target = self.url.rstrip("/") + "/" + urllib.parse.quote(self.topic, safe="")
        headers = {
            # Header values must be Latin-1; ntfy accepts RFC 2047 for others.
            "Title": _header(title),
            "Priority": str(PRIORITIES.get(priority, 3)),
            "Content-Type": "text/plain; charset=utf-8",
        }
        if tags:
            headers["Tags"] = ",".join(tags)
        token = self._token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(target, data=message.encode("utf-8"), headers=headers, method="POST")
        try:
            with _opener.open(req, timeout=10) as resp:
                ok = 200 <= resp.status < 300
        except urllib.error.HTTPError as exc:
            log.warning("ntfy refused the alert: HTTP %d", exc.code)
            return False
        except (urllib.error.URLError, OSError) as exc:
            log.warning("ntfy unreachable: %s", type(exc).__name__)
            return False
        return ok

    async def send(self, title: str, message: str, priority: str = "default", tags: list[str] | None = None) -> bool:
        return await asyncio.to_thread(self.send_sync, title, message, priority, tags)


def _header(value: str) -> str:
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        import base64

        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="
