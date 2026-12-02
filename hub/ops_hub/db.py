# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLite storage for the hub.

One connection, guarded by a lock. Writes are small and infrequent (agent
snapshots when something changes, heartbeats, layout saves), so this stays
light enough for a Raspberry Pi.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    name        TEXT PRIMARY KEY,
    key_hash    TEXT NOT NULL UNIQUE,
    address     TEXT,
    created_at  REAL NOT NULL,
    last_seen   REAL,
    agent_info  TEXT,
    snapshot    TEXT,
    snapshot_at REAL
);
"""


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass
class NodeRow:
    name: str
    address: str | None
    created_at: float
    last_seen: float | None
    agent_info: dict[str, Any] | None
    snapshot: dict[str, Any] | None
    snapshot_at: float | None


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            if self.get_meta("schema_version") is None:
                self.set_meta("schema_version", str(SCHEMA_VERSION))
            if self.get_meta("term") is None:
                self.set_meta("term", "1")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # --- meta and settings -------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    @property
    def term(self) -> int:
        return int(self.get_meta("term") or "1")

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, separators=(",", ":"))),
            )

    # --- nodes -------------------------------------------------------------

    def add_node(self, name: str, key: str, address: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO nodes (name, key_hash, address, created_at) VALUES (?, ?, ?, ?)",
                (name, hash_key(key), address, time.time()),
            )

    def set_node_key(self, name: str, key: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE nodes SET key_hash = ? WHERE name = ?", (hash_key(key), name)
            )
        return cur.rowcount == 1

    def remove_node(self, name: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM nodes WHERE name = ?", (name,))
        return cur.rowcount == 1

    def node_for_key(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT name FROM nodes WHERE key_hash = ?", (hash_key(key),)
            ).fetchone()
        return row["name"] if row else None

    def set_node_address(self, name: str, address: str | None) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE nodes SET address = ? WHERE name = ?", (address, name))
        return cur.rowcount == 1

    def touch_node(self, name: str, when: float | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE nodes SET last_seen = ? WHERE name = ?", (when or time.time(), name)
            )

    def set_agent_info(self, name: str, info: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE nodes SET agent_info = ?, last_seen = ? WHERE name = ?",
                (json.dumps(info, separators=(",", ":")), time.time(), name),
            )

    def set_snapshot(self, name: str, snapshot: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE nodes SET snapshot = ?, snapshot_at = ?, last_seen = ? WHERE name = ?",
                (json.dumps(snapshot, separators=(",", ":")), now, now, name),
            )

    def list_nodes(self) -> list[NodeRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, address, created_at, last_seen, agent_info, snapshot, snapshot_at "
                "FROM nodes ORDER BY name"
            ).fetchall()
        return [
            NodeRow(
                name=r["name"],
                address=r["address"],
                created_at=r["created_at"],
                last_seen=r["last_seen"],
                agent_info=json.loads(r["agent_info"]) if r["agent_info"] else None,
                snapshot=json.loads(r["snapshot"]) if r["snapshot"] else None,
                snapshot_at=r["snapshot_at"],
            )
            for r in rows
        ]
