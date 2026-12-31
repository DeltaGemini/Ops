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
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("ops.ntfy")

PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}

# Which kinds of notification the owner wants, as {kind: on}. A setting, so
# a standby that sends alerts while the primary is down follows the same
# choices.
KINDS_SETTING = "ntfy_kinds"

# Every kind of notification Ops sends: id, label, on unless turned off.
# New kinds that could be noisy start off.
KINDS: list[tuple[str, str, bool]] = [
    ("nodes", "A node goes offline or comes back", True),
    ("hubs", "A hub goes offline or comes back", True),
    ("control", "A hub takes over or hands control back", True),
    ("hot", "A node is running hot", True),
    ("disks", "A disk is nearly full or filling up fast", True),
    ("containers", "A container crashes, keeps restarting or turns unhealthy", True),
    ("services", "A container's web address stops answering, or answers again", True),
    ("findings", "There are new security findings", True),
    ("job_failed", "An update or container action needs attention", True),
    ("auto_update", "Containers are updated automatically", True),
    ("held", "An automatic update is held for you, or an urgent security update needs you", True),
    ("power", "A shutdown or reboot is sent from Ops", True),
    ("updates", "New updates are waiting", False),
    ("majors", "A new major version is available", False),
    ("digest_daily", "Every day at 08:00: a summary of the last day", False),
    ("digest_weekly", "Every Monday at 08:00: a summary of the last week", False),
]
KIND_IDS = frozenset(k for k, _, _ in KINDS)


def kinds_view(chosen: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every kind with whether it is on, for the API."""
    chosen = chosen or {}
    return [{"id": k, "label": label, "on": bool(chosen.get(k, default))} for k, label, default in KINDS]


def kind_on(chosen: dict[str, Any] | None, kind: str) -> bool:
    default = next((d for k, _, d in KINDS if k == kind), True)
    return bool((chosen or {}).get(kind, default))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class Notifier:
    url: str | None = None
    topic: str | None = None
    token_file: Path | None = None
    # Returns the owner's choices ({kind: on}); None sends every kind.
    choices: Callable[[], dict[str, Any] | None] | None = field(default=None, compare=False)

    def wants(self, kind: str | None) -> bool:
        if kind is None or self.choices is None:
            return True
        try:
            return kind_on(self.choices(), kind)
        except Exception:  # noqa: BLE001 - never lose an alert to a settings read
            log.exception("could not read the notification choices")
            return True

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

    async def send(self, title: str, message: str, priority: str = "default", tags: list[str] | None = None,
                   kind: str | None = None) -> bool:
        """Send unless the owner turned this kind of notification off.
        Messages without a kind (the test alert) always go."""
        if not self.configured or not self.wants(kind):
            return False
        return await asyncio.to_thread(self.send_sync, title, message, priority, tags)


def _header(value: str) -> str:
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        import base64

        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="
