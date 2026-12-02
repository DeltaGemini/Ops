# SPDX-License-Identifier: AGPL-3.0-or-later
"""Copying the primary hub's database to the standby.

The primary serves a consistent copy (SQLite backup API, into memory,
gzip-compressed) on its agent endpoint to registered peers. The standby
fetches it about once a minute over TLS, pinning the primary's certificate
fingerprint before it sends its key.

The standby never writes to the primary. It keeps what agents tell it
directly (when they fall back to it) in a separate local database, and
rebuilds the database it serves from each fresh copy plus that local data.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import http.client
import io
import logging
import os
import socket
import sqlite3
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .db import SCHEMA_VERSION, schema_version_of

log = logging.getLogger("ops.replication")

REPLICA_PATH = "/peer/v1/replica"
MAX_COMPRESSED = 256 * 1024 * 1024
MAX_DATABASE = 1024 * 1024 * 1024
TIMEOUT = 30.0
# Serving the copy costs the primary some CPU, so a peer may not ask more
# often than this.
MIN_REQUEST_GAP = 10.0


class ReplicaError(RuntimeError):
    pass


def peer_timeout(interval: int, offline_after: float) -> float:
    """How long a missing copy may take before the other hub counts as down."""
    return max(offline_after, 2.5 * interval)


# --- standby side: fetch ----------------------------------------------------


def _fingerprint(der: bytes) -> str:
    return "sha256:" + hashlib.sha256(der).hexdigest()


def fetch_replica(url: str, fingerprint: str, key: str, interval: int, hub_name: str) -> tuple[bytes, dict[str, str]]:
    """Download the primary's database copy. Returns (gzip bytes, headers)."""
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
        conn.request(
            "GET",
            REPLICA_PATH,
            headers={
                "Authorization": f"Bearer {key}",
                "User-Agent": f"ops-hub/{__version__}",
                "X-Ops-Hub-Name": hub_name,
                "X-Ops-Replica-Interval": str(interval),
            },
        )
        resp = conn.getresponse()
        if resp.status != 200:
            detail = resp.read(500).decode("utf-8", "replace")
            raise ReplicaError(f"primary answered {resp.status}: {detail}")
        body = resp.read(MAX_COMPRESSED + 1)
        if len(body) > MAX_COMPRESSED:
            raise ReplicaError("copy from the primary is too large")
        return body, {k.lower(): v for k, v in resp.getheaders()}
    except (OSError, http.client.HTTPException) as exc:
        raise ReplicaError(f"copy from the primary failed: {exc}") from None
    finally:
        conn.close()


def _gunzip(data: bytes, dest: Path) -> None:
    written = 0
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as src, open(dest, "wb") as out:
        while chunk := src.read(1024 * 1024):
            written += len(chunk)
            if written > MAX_DATABASE:
                raise ReplicaError("copy from the primary is too large")
            out.write(chunk)


# --- standby side: merge ------------------------------------------------------

_MERGE = [
    # Live state agents reported to the standby while it was newer than what
    # the primary had.
    """UPDATE nodes SET agent_info = l.agent_info, snapshot = l.snapshot, snapshot_at = l.snapshot_at,
           metrics = l.metrics, metrics_at = l.metrics_at, last_seen = l.last_seen
       FROM l.nodes AS l
       WHERE l.name = nodes.name AND l.last_seen IS NOT NULL AND l.last_seen > COALESCE(nodes.last_seen, 0)""",
    "INSERT OR IGNORE INTO samples SELECT node, series, ts, value FROM l.samples",
    "INSERT OR IGNORE INTO rollups SELECT node, series, ts, avg, min, max, n FROM l.rollups",
    """INSERT INTO outages (node, source, started_at, ended_at, local_network)
       SELECT o.node, o.source, o.started_at, o.ended_at, o.local_network FROM l.outages AS o
       WHERE NOT EXISTS (SELECT 1 FROM outages m
                         WHERE m.node = o.node AND m.source = o.source AND m.started_at = o.started_at)""",
]


def prepare_serving(gz: bytes, local_db: Path, dest: Path) -> dict[str, Any]:
    """Unpack a copy into `dest`, check it, and merge the standby's local
    data into it. Returns facts about the copy."""
    tmp = dest.with_name(dest.name + ".part")
    for leftover in (tmp, Path(str(tmp) + "-journal")):
        leftover.unlink(missing_ok=True)
    try:
        _gunzip(gz, tmp)
        try:
            version = schema_version_of(tmp)
        except sqlite3.DatabaseError as exc:
            raise ReplicaError(f"copy from the primary is not a database: {exc}") from None
        if version > SCHEMA_VERSION:
            raise ReplicaError(
                f"the primary runs a newer Ops (schema {version}, this hub has {SCHEMA_VERSION}); update the standby"
            )
        conn = sqlite3.connect(tmp, isolation_level=None)
        try:
            ok = conn.execute("PRAGMA quick_check").fetchone()[0]
            if ok != "ok":
                raise ReplicaError(f"copy from the primary failed its integrity check: {ok}")
            conn.execute("PRAGMA journal_mode=DELETE")
            if version < SCHEMA_VERSION:
                conn.close()
                from .db import Database

                Database(tmp).close()  # bring an older primary's copy up to this schema
                conn = sqlite3.connect(tmp, isolation_level=None)
                conn.execute("PRAGMA journal_mode=DELETE")
            nodes = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            if local_db.exists():
                conn.execute("ATTACH DATABASE ? AS l", (str(local_db),))
                conn.execute("BEGIN")
                for sql in _MERGE:
                    conn.execute(sql)
                conn.execute("COMMIT")
                conn.execute("DETACH DATABASE l")
        finally:
            conn.close()
        return {"schema": version, "nodes": nodes, "bytes": tmp.stat().st_size}
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# --- standby side: the loop -----------------------------------------------------


@dataclass
class Replicator:
    """Runs on the standby: fetch, check, merge and swap, every interval."""

    state: Any  # HubState
    started_at: float = field(default_factory=time.time)
    last_ok: float | None = None
    last_attempt: float | None = None
    error: str | None = None
    primary_name: str | None = None
    primary_term: int | None = None
    copy_bytes: int | None = None

    def status(self) -> dict[str, Any]:
        s = self.state.settings
        return {
            "name": self.primary_name,
            "url": s.primary_url,
            "last_copy_at": self.last_ok,
            "last_attempt_at": self.last_attempt,
            "error": self.error,
            "interval": s.replica_interval,
            "reachable": self.reachable(),
        }

    def reachable(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        s = self.state.settings
        limit = peer_timeout(s.replica_interval, s.offline_after)
        if self.last_ok is None:
            # Not copied yet: give it the same allowance from start-up.
            return now - self.started_at < limit
        return now - self.last_ok < limit

    def _key(self) -> str:
        path: Path = self.state.settings.peer_key_file
        try:
            return path.read_text().strip()
        except OSError as exc:
            raise ReplicaError(f"can't read OPS_PEER_KEY_FILE: {exc.strerror}") from None

    def sync_once(self) -> None:
        s = self.state.settings
        self.last_attempt = time.time()
        gz, headers = fetch_replica(
            s.primary_url, s.primary_fingerprint, self._key(), s.replica_interval, s.hub_name
        )
        info = prepare_serving(gz, s.local_db_path, s.db_path.with_name("serving.db"))
        self.state.db.replace_with(s.db_path.with_name("serving.db.part"))
        self.last_ok = time.time()
        self.error = None
        self.primary_name = headers.get("x-ops-hub-name") or self.primary_name
        term = headers.get("x-ops-term", "")
        self.primary_term = int(term) if term.isdigit() else self.primary_term
        self.copy_bytes = info["bytes"]

    async def run(self) -> None:
        interval = self.state.settings.replica_interval
        while True:
            try:
                await asyncio.to_thread(self.sync_once)
                log.debug("copied the primary's database (%d bytes)", self.copy_bytes or 0)
            except ReplicaError as exc:
                if str(exc) != self.error:
                    log.warning("%s", exc)
                self.error = str(exc)
            except Exception as exc:  # noqa: BLE001 - keep trying whatever happens
                log.exception("copying the primary's database failed")
                self.error = f"unexpected error: {exc}"
            await asyncio.sleep(interval)


def remove_stale_parts(data_dir: Path) -> None:
    for name in ("serving.db.part", "serving.db.part-journal"):
        try:
            os.remove(data_dir / name)
        except FileNotFoundError:
            pass
