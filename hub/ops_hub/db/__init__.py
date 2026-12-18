# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLite storage for the hub.

One connection, guarded by a lock. Writes are small and infrequent (agent
snapshots when something changes, heartbeats, layout saves), so this stays
light enough for a Raspberry Pi.
"""

from __future__ import annotations

import functools
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .history import HistoryMixin
from .nodes import NodeRow, NodesMixin
from .schema import (
    _NODE_COLUMNS,
    _REVISIONS,
    _SCHEMA,
    OLD_THEME_IDS,
    SCHEMA_VERSION,
    THEME_NAMES,
    _digest,
    hash_key,
)

__all__ = ["SCHEMA_VERSION", "Database", "NodeRow", "SchemaTooNew", "hash_key", "serialized"]


def serialized(fn):
    """Run a read-modify-write of settings as one step: two writers at once
    (a worker result and an API call, say) can't lose each other's change.
    The first argument is the Database, or has `.db` or `.state.db`."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        target = args[0]
        db = target if isinstance(target, Database) else getattr(target, "db", None) or target.state.db
        with db._lock:
            return fn(*args, **kwargs)

    return wrapper


class SchemaTooNew(RuntimeError):
    """The database was written by a newer version of Ops."""


class Database(NodesMixin, HistoryMixin):
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._open()

    def _open(self) -> None:
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            have = {r["name"] for r in self._conn.execute("PRAGMA table_info(nodes)")}
            for column, kind in _NODE_COLUMNS.items():
                if column not in have:
                    self._conn.execute(f"ALTER TABLE nodes ADD COLUMN {column} {kind}")
            self._conn.executescript(_REVISIONS)
            self._setup_version: tuple[int, str] | None = None
            self._snapshots: dict[str, tuple[float | None, dict[str, Any] | None]] = {}
            version = self.get_meta("schema_version")
            if version is not None and int(version) > SCHEMA_VERSION:
                self._conn.close()
                raise SchemaTooNew(f"database schema {version} is newer than this Ops ({SCHEMA_VERSION})")
            if version is None or int(version) < SCHEMA_VERSION:
                self.set_meta("schema_version", str(SCHEMA_VERSION))
            if self.get_meta("term") is None:
                self.set_meta("term", "1")
            if self.get_meta("theme_names") != THEME_NAMES:
                theme = self.get_setting("theme")
                if theme in OLD_THEME_IDS:
                    self.set_setting("theme", OLD_THEME_IDS[theme])
                self.set_meta("theme_names", THEME_NAMES)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- setup shared with the standby ----------------------------------------

    def export_setup(self, have: dict[str, str] | None = None) -> dict[str, Any]:
        """What a standby copies: settings (layout, links, theme), node
        registrations and their settings, and widget settings. Live state and
        history stay with each hub, which hears from every agent itself.

        `have` is the standby's {setting: digest} (see setting_digests).
        Settings it already holds are left out and listed under "kept", so
        an update check doesn't send the background image again."""
        with self._lock:
            settings = {r["key"]: r["value"] for r in self._conn.execute("SELECT key, value FROM settings ORDER BY key")}
            kept: list[str] = []
            if have:
                kept = [k for k, v in settings.items() if have.get(k) == _digest(v)]
                for k in kept:
                    del settings[k]
            nodes = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT name, key_hash, address, created_at, prefs FROM nodes ORDER BY name"
                )
            ]
            widgets = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT item, url, secret, insecure_tls, updated_at FROM widget_config ORDER BY item"
                )
            ]
        out = {"schema": SCHEMA_VERSION, "theme_names": THEME_NAMES, "settings": settings, "nodes": nodes,
               "widgets": widgets}
        if have is not None:
            out["kept"] = kept
        return out

    def setting_digests(self) -> dict[str, str]:
        """{setting: short digest of its stored value}, for export_setup."""
        with self._lock:
            return {r["key"]: _digest(r["value"]) for r in self._conn.execute("SELECT key, value FROM settings")}

    def revision(self, name: str) -> int:
        """A counter that goes up whenever the setup ("setup") or any
        setting ("settings") changes; for caches."""
        with self._lock:
            row = self._conn.execute("SELECT n FROM temp.revisions WHERE name = ?", (name,)).fetchone()
        return int(row["n"]) if row else 0

    def setup_version(self) -> str:
        """Changes whenever anything in export_setup() changes. A hash of
        the setup, so two hubs with the same setup agree; worked out again
        only after a change."""
        with self._lock:
            rev = self.revision("setup")
            if self._setup_version and self._setup_version[0] == rev:
                return self._setup_version[1]
            version = self._hash_setup()
            self._setup_version = (rev, version)
            return version

    def _hash_setup(self) -> str:
        setup = self.export_setup()
        setup.pop("schema")
        setup.pop("theme_names", None)
        blob = json.dumps(setup, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def import_setup(self, setup: dict[str, Any]) -> None:
        """Make this hub's setup match the primary's, keeping its own live
        state and history. Nodes the primary no longer has are removed."""
        if int(setup.get("schema", 0)) > SCHEMA_VERSION:
            raise SchemaTooNew(f"setup from schema {setup.get('schema')}, this Ops has {SCHEMA_VERSION}")
        nodes = setup.get("nodes") or []
        names = [n["name"] for n in nodes]
        settings = dict(setup.get("settings") or {})
        kept = [k for k in setup.get("kept") or [] if isinstance(k, str) and k not in settings]
        if kept:
            # Settings the primary left out because this hub has them already.
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT key, value FROM settings WHERE key IN ({','.join('?' * len(kept))})", kept
                ).fetchall()
            mine = {r["key"]: r["value"] for r in rows}
            missing = [k for k in kept if k not in mine]
            if missing:
                raise ValueError(f"settings left out that this hub doesn't have: {', '.join(missing[:5])}")
            settings.update(mine)
        if setup.get("theme_names") != THEME_NAMES and "theme" in settings:
            # From a primary that still uses the old theme names.
            try:
                old = json.loads(settings["theme"])
            except (TypeError, ValueError):
                old = None
            if old in OLD_THEME_IDS:
                settings["theme"] = json.dumps(OLD_THEME_IDS[old])
        with self.transaction() as conn:
            conn.execute("DELETE FROM settings")
            conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", list(settings.items()))
            gone = [
                r["name"]
                for r in conn.execute("SELECT name FROM nodes")
                if r["name"] not in names
            ]
            for name in gone:
                conn.execute("DELETE FROM nodes WHERE name = ?", (name,))
                for table in ("samples", "rollups", "outages"):
                    conn.execute(f"DELETE FROM {table} WHERE node = ?", (name,))
            # Keys must stay unique while they're rewritten (a key can move
            # between nodes when one is removed and another added).
            conn.execute("UPDATE nodes SET key_hash = 'pending:' || name")
            conn.executemany(
                "INSERT INTO nodes (name, key_hash, address, created_at, prefs) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET key_hash = excluded.key_hash, address = excluded.address, "
                "created_at = excluded.created_at, prefs = excluded.prefs",
                [(n["name"], n["key_hash"], n.get("address"), n["created_at"], n.get("prefs")) for n in nodes],
            )
            conn.execute("DELETE FROM widget_config")
            conn.executemany(
                "INSERT INTO widget_config (item, url, secret, insecure_tls, updated_at) VALUES (?, ?, ?, ?, ?)",
                [
                    (w["item"], w.get("url"), w.get("secret"), int(bool(w.get("insecure_tls"))), w["updated_at"])
                    for w in setup.get("widgets") or []
                ],
            )

    # --- peers ---------------------------------------------------------------

    def add_peer(self, name: str, key: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO peers (name, key_hash, created_at) VALUES (?, ?, ?)",
                (name, hash_key(key), time.time()),
            )

    def set_peer_key(self, name: str, key: str) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE peers SET key_hash = ? WHERE name = ?", (hash_key(key), name))
        return cur.rowcount == 1

    def remove_peer(self, name: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM peers WHERE name = ?", (name,))
        return cur.rowcount == 1

    def peer_for_key(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT name FROM peers WHERE key_hash = ?", (hash_key(key),)).fetchone()
        return row["name"] if row else None

    def touch_peer(self, name: str, info: dict[str, Any], when: float | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE peers SET last_seen = ?, info = ? WHERE name = ?",
                (when or time.time(), json.dumps(info, separators=(",", ":")), name),
            )

    def list_peers(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT name, created_at, last_seen, info FROM peers ORDER BY name").fetchall()
        return [{**dict(r), "info": json.loads(r["info"]) if r["info"] else {}} for r in rows]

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
