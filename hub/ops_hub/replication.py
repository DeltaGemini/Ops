# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keeping the standby hub's setup in step with the primary's.

Agents report to every hub at once, so each hub has the live state and
keeps its own history; none of that is copied. Only the setup is: layout,
links and theme, node registrations and settings, and widget settings (see
Database.export_setup).

The standby checks in with the primary every `OPS_PEER_INTERVAL` seconds
(60 by default) over TLS, pinning the primary's certificate before it sends
its key. The check-in tells both hubs the other is alive, and carries a
version of the primary's setup. The standby fetches the setup only when that
version differs from its own, and at least once a day. It never writes to
the primary, except while it is in control after a takeover: then it
sends its setup and update history to the primary instead of copying the
primary's (see control.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import logging
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import __version__, control
from .db import SchemaTooNew

log = logging.getLogger("ops.replication")

CHECKIN_PATH = "/peer/v1/checkin"
SETUP_PATH = "/peer/v1/setup"
# While the standby is in control, it sends its setup and update history
# here (the only time it sends anything but a check-in).
COPY_PATH = "/peer/v1/takeover-copy"
MAX_SETUP = 16 * 1024 * 1024
TIMEOUT = 30.0
# A peer may not call the same endpoint more often than this.
MIN_REQUEST_GAP = 5.0
# Fetch the setup at least this often, even when the versions match.
SETUP_MAX_AGE = 86400.0


class ReplicaError(RuntimeError):
    pass


def peer_timeout(interval: int, offline_after: float) -> float:
    """How long missing check-ins may take before the other hub counts as down."""
    return max(offline_after, 2.5 * interval)


# --- standby side: requests ---------------------------------------------------


def _fingerprint(der: bytes) -> str:
    return "sha256:" + hashlib.sha256(der).hexdigest()


def peer_get(url: str, fingerprint: str, key: str, path: str, headers: dict[str, str],
             method: str = "GET", body: bytes | None = None) -> tuple[bytes, dict[str, str]]:
    """GET (or POST) `path` on the primary's agent endpoint. Returns (body, headers)."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ReplicaError(f"primary URL must be https://HOST:PORT, got {url!r}")
    ctx = ssl.create_default_context()
    # Chain and hostname checks are replaced by the fingerprint pin below,
    # checked before any request (and so before the key) is sent.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=TIMEOUT, context=ctx)
    try:
        try:
            conn.connect()
        except (OSError, socket.timeout) as exc:
            raise ReplicaError(f"can't reach the primary: {exc.strerror or exc}") from None
        der = conn.sock.getpeercert(binary_form=True) if conn.sock else None
        got = _fingerprint(der or b"")
        if got != fingerprint:
            raise ReplicaError(f"primary certificate fingerprint {got} does not match the pinned {fingerprint}")
        extra = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(
            method,
            path,
            body=body,
            headers={"Authorization": f"Bearer {key}", "User-Agent": f"ops-hub/{__version__}", **extra, **headers},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            detail = resp.read(500).decode("utf-8", "replace")
            raise ReplicaError(f"primary answered {resp.status}: {detail}")
        body = resp.read(MAX_SETUP + 1)
        if len(body) > MAX_SETUP:
            raise ReplicaError("answer from the primary is too large")
        return body, {k.lower(): v for k, v in resp.getheaders()}
    except (OSError, http.client.HTTPException) as exc:
        raise ReplicaError(f"request to the primary failed: {exc}") from None
    finally:
        conn.close()


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError:
        raise ReplicaError("the primary sent something that isn't JSON") from None
    if not isinstance(data, dict):
        raise ReplicaError("the primary sent an unexpected answer")
    return data


# --- standby side: the loop -----------------------------------------------------


@dataclass
class Replicator:
    """Runs on the standby: check in, and copy the setup when it changed."""

    state: Any  # HubState
    started_at: float = field(default_factory=time.time)
    last_ok: float | None = None  # last successful check-in
    last_attempt: float | None = None
    last_setup_at: float | None = None
    error: str | None = None
    primary_name: str | None = None
    primary_term: int | None = None
    primary_version: str | None = None

    def status(self) -> dict[str, Any]:
        s = self.state.settings
        return {
            "name": self.primary_name,
            "url": s.primary_url,
            "last_checkin_at": self.last_ok,
            "last_attempt_at": self.last_attempt,
            "last_setup_at": self.last_setup_at,
            "error": self.error,
            "interval": s.peer_interval,
            "reachable": self.reachable(),
        }

    def reachable(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        s = self.state.settings
        limit = peer_timeout(s.peer_interval, s.offline_after)
        if self.last_ok is None:
            # Not checked in yet: give it the same allowance from start-up.
            return now - self.started_at < limit
        return now - self.last_ok < limit

    def _key(self) -> str:
        path = self.state.settings.peer_key_file
        try:
            return path.read_text().strip()
        except OSError as exc:
            raise ReplicaError(f"can't read OPS_PEER_KEY_FILE: {exc.strerror}") from None

    def _get(self, path: str, headers: dict[str, str] | None = None, body: bytes | None = None) -> tuple[bytes, dict[str, str]]:
        s = self.state.settings
        method = "POST" if body is not None else "GET"
        return peer_get(s.primary_url, s.primary_fingerprint, self._key(), path, headers or {}, method, body)

    def sync_once(self, now: float | None = None) -> bool:
        """One check-in, plus a setup copy if needed. Returns True if the
        setup was copied."""
        s, db = self.state.settings, self.state.db
        self.last_attempt = time.time() if now is None else now
        mine = db.setup_version()
        took = control.control(db).get("at") if self.state.role == "primary" else None
        body, _ = self._get(
            CHECKIN_PATH,
            {
                "X-Ops-Hub-Name": s.hub_name,
                "X-Ops-Peer-Interval": str(s.peer_interval),
                "X-Ops-Setup-Version": mine,
                "X-Ops-Role": self.state.role,
                "X-Ops-Term": str(db.term),
                **({"X-Ops-Took-Over-At": str(took)} if took else {}),
            },
        )
        info = _json(body)
        self.last_ok = time.time() if now is None else now
        self.error = None
        name = str(info.get("hub_name") or "")[:64] or self.primary_name
        if name != self.primary_name:
            self.primary_name = name
            db.set_meta("primary_name", name or "")
        term = info.get("term")
        self.primary_term = term if isinstance(term, int) else self.primary_term
        self.primary_version = str(info.get("version") or "")[:32] or None
        control.note_peer_term(db, term)
        if self.state.role == "primary":
            # In control after a takeover. Step down if the primary took
            # control back; otherwise send it our setup and update history.
            if control.should_step_down(self.state, str(info.get("role") or "primary"), term):
                control.step_down(self.state, self.primary_name, term)
            else:
                self.push_copy(info)
                return False
        theirs = info.get("setup_version")
        stale = self.last_setup_at is None or self.last_ok - self.last_setup_at >= SETUP_MAX_AGE
        if theirs == mine and not stale:
            return False
        headers = {"X-Ops-Hub-Name": s.hub_name}
        have = json.dumps(db.setting_digests(), separators=(",", ":"))
        if len(have) <= 16384 and not stale:
            # Only the settings that changed are sent; a full copy at least
            # once a day.
            headers["X-Ops-Have-Settings"] = have
        body, _ = self._get(SETUP_PATH, headers)
        setup = _json(body)
        try:
            db.import_setup(setup)
        except SchemaTooNew:
            raise ReplicaError(
                f"the primary runs a newer Ops ({self.primary_version or 'unknown version'}); update the standby"
            ) from None
        except (KeyError, TypeError, ValueError) as exc:
            raise ReplicaError(f"the setup from the primary couldn't be applied: {exc}") from None
        self.last_setup_at = self.last_ok
        db.set_meta("setup_copied_at", str(self.last_setup_at))
        log.info("copied the setup from %s (version %s)", self.primary_name or "the primary", db.setup_version())
        return True

    def push_copy(self, info: dict[str, Any]) -> bool:
        """Send the primary our setup and update history when its copy is
        out of date. Returns True if a copy was sent."""
        copy = control.build_copy(self.state)
        if info.get("copy_version") == copy["version"]:
            return False
        body = json.dumps(copy, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_SETUP:
            raise ReplicaError("the setup is too large to send to the primary")
        self._get(COPY_PATH, {"X-Ops-Hub-Name": self.state.settings.hub_name}, body)
        log.info("sent the setup and update history to %s", self.primary_name or "the primary")
        return True

    async def run(self) -> None:
        self.primary_name = self.state.db.get_meta("primary_name") or None
        copied = self.state.db.get_meta("setup_copied_at")
        if copied:
            try:
                self.last_setup_at = float(copied)
            except ValueError:
                pass
        while True:
            try:
                await asyncio.to_thread(self.sync_once)
            except ReplicaError as exc:
                if str(exc) != self.error:
                    log.warning("%s", exc)
                self.error = str(exc)
            except Exception as exc:  # noqa: BLE001 - keep trying whatever happens
                log.exception("checking in with the primary failed")
                self.error = f"unexpected error: {exc}"
            await asyncio.sleep(self.state.settings.peer_interval)
