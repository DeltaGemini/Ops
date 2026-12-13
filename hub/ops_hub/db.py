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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 3

# Theme ids were renamed in 0.12: "console" became "jefferies", and the
# theme 0.11.1 called "jefferies" became "occupation". Databases and setups
# from before carry no "theme_names" marker and are moved over once.
THEME_NAMES = "2"
OLD_THEME_IDS = {"console": "jefferies", "jefferies": "occupation"}

def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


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
-- Metrics history: full resolution for 48 hours ...
CREATE TABLE IF NOT EXISTS samples (
    node   TEXT NOT NULL,
    series TEXT NOT NULL,
    ts     INTEGER NOT NULL,
    value  REAL NOT NULL,
    PRIMARY KEY (node, series, ts)
) WITHOUT ROWID;
-- ... and 5-minute averages for 30 days.
CREATE TABLE IF NOT EXISTS rollups (
    node   TEXT NOT NULL,
    series TEXT NOT NULL,
    ts     INTEGER NOT NULL,
    avg    REAL NOT NULL,
    min    REAL NOT NULL,
    max    REAL NOT NULL,
    n      INTEGER NOT NULL,
    PRIMARY KEY (node, series, ts)
) WITHOUT ROWID;
-- Outages as seen by the hub (source 'hub') and reported afterwards by the
-- node's agent (source 'agent').
CREATE TABLE IF NOT EXISTS outages (
    id            INTEGER PRIMARY KEY,
    node          TEXT NOT NULL,
    source        TEXT NOT NULL,
    started_at    REAL NOT NULL,
    ended_at      REAL,
    local_network TEXT
);
CREATE INDEX IF NOT EXISTS outages_node ON outages (node, started_at);
-- Other hubs allowed to copy this hub's database (the standby). Keys are
-- stored only as a hash.
CREATE TABLE IF NOT EXISTS peers (
    name       TEXT PRIMARY KEY,
    key_hash   TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen  REAL,
    info       TEXT
);
-- Update and rollback jobs: what was asked, each step's result.
CREATE TABLE IF NOT EXISTS update_jobs (
    id          TEXT PRIMARY KEY,
    created_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,
    data        TEXT NOT NULL
);
-- Per-tile widget settings. `secret` is encrypted (see secretbox.py).
CREATE TABLE IF NOT EXISTS widget_config (
    item         TEXT PRIMARY KEY,
    url          TEXT,
    secret       TEXT,
    insecure_tls INTEGER NOT NULL DEFAULT 0,
    updated_at   REAL NOT NULL
);
"""

# Change counters kept for this connection only (TEMP: nothing is stored).
# "setup" goes up whenever anything export_setup() returns may have
# changed, "settings" whenever any setting does. Triggers keep them, so no
# write path can forget to.
_REVISIONS = """
CREATE TEMP TABLE IF NOT EXISTS revisions (name TEXT PRIMARY KEY, n INTEGER NOT NULL);
INSERT OR IGNORE INTO revisions VALUES ('setup', 0), ('settings', 0);
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_ins AFTER INSERT ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_upd AFTER UPDATE ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_del AFTER DELETE ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_ins AFTER INSERT ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_del AFTER DELETE ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_upd AFTER UPDATE OF name, key_hash, address, created_at, prefs ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_ins AFTER INSERT ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_upd AFTER UPDATE ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_del AFTER DELETE ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
"""

# Columns added after the first release, applied to older databases.
_NODE_COLUMNS = {
    "metrics": "TEXT",
    "metrics_at": "REAL",
    "prefs": "TEXT",
}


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
    metrics: dict[str, Any] | None = None
    metrics_at: float | None = None
    prefs: dict[str, Any] | None = None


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


class Database:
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

    # --- update jobs ---------------------------------------------------------

    def save_job(self, job: dict[str, Any], keep: int = 200) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO update_jobs (id, created_at, finished_at, status, data) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET finished_at = excluded.finished_at, status = excluded.status, "
                "data = excluded.data",
                (job["id"], job["created_at"], job.get("finished_at"), job["status"], json.dumps(job)),
            )
            self._conn.execute(
                "DELETE FROM update_jobs WHERE id NOT IN (SELECT id FROM update_jobs ORDER BY created_at DESC LIMIT ?)",
                (keep,),
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT data FROM update_jobs WHERE id = ?", (job_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM update_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def interrupt_jobs(self, keep_self_restart: bool = False) -> int:
        """Mark jobs left running by a hub restart as interrupted. With
        keep_self_restart, a job whose last step restarted this hub on
        purpose (it updated its own container) stays running, to be
        finished once the hub is back."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM update_jobs WHERE status = 'running'").fetchall()
        n = 0
        for r in rows:
            job = json.loads(r["data"])
            if keep_self_restart and any(i.get("self_restart") and i.get("status") == "checking"
                                         for i in job.get("items", [])):
                continue
            n += 1
            job["status"] = "interrupted"
            job["finished_at"] = job.get("finished_at") or time.time()
            for item in job.get("items", []):
                if item.get("status") in ("waiting", "running", "checking"):
                    item["status"] = "interrupted"
            self.save_job(job)
        return n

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
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM nodes WHERE name = ?", (name,))
            for table in ("samples", "rollups", "outages"):
                conn.execute(f"DELETE FROM {table} WHERE node = ?", (name,))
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
            self._snapshots.pop(name, None)
            self._conn.execute(
                "UPDATE nodes SET snapshot = ?, snapshot_at = ?, last_seen = ? WHERE name = ?",
                (json.dumps(snapshot, separators=(",", ":")), now, now, name),
            )

    def list_nodes(self) -> list[NodeRow]:
        """Every node. Snapshots are decoded only when they change and
        shared between calls: treat them as read-only."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, address, created_at, last_seen, agent_info, snapshot_at, "
                "metrics, metrics_at, prefs FROM nodes ORDER BY name"
            ).fetchall()
            snapshots: dict[str, dict[str, Any] | None] = {}
            for r in rows:
                cached = self._snapshots.get(r["name"])
                if cached is None or cached[0] != r["snapshot_at"] or r["snapshot_at"] is None:
                    raw = self._conn.execute("SELECT snapshot FROM nodes WHERE name = ?", (r["name"],)).fetchone()
                    cached = (r["snapshot_at"], json.loads(raw["snapshot"]) if raw and raw["snapshot"] else None)
                    self._snapshots[r["name"]] = cached
                snapshots[r["name"]] = cached[1]
            for gone in set(self._snapshots) - set(snapshots):
                del self._snapshots[gone]
        return [
            NodeRow(
                name=r["name"],
                address=r["address"],
                created_at=r["created_at"],
                last_seen=r["last_seen"],
                agent_info=json.loads(r["agent_info"]) if r["agent_info"] else None,
                snapshot=snapshots[r["name"]],
                snapshot_at=r["snapshot_at"],
                metrics=json.loads(r["metrics"]) if r["metrics"] else None,
                metrics_at=r["metrics_at"],
                prefs=json.loads(r["prefs"]) if r["prefs"] else None,
            )
            for r in rows
        ]

    def get_node(self, name: str) -> NodeRow | None:
        return next((n for n in self.list_nodes() if n.name == name), None)

    def set_node_prefs(self, name: str, prefs: dict[str, Any]) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE nodes SET prefs = ? WHERE name = ?",
                (json.dumps(prefs, separators=(",", ":")), name),
            )
        return cur.rowcount == 1

    # --- metrics -------------------------------------------------------------

    def store_metrics(self, name: str, latest: dict[str, Any], points: dict[str, float], ts: int) -> None:
        """Keep the latest full reading on the node and one sample per series."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE nodes SET metrics = ?, metrics_at = ?, last_seen = ? WHERE name = ?",
                (json.dumps(latest, separators=(",", ":")), float(ts), time.time(), name),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO samples (node, series, ts, value) VALUES (?, ?, ?, ?)",
                [(name, series, ts, value) for series, value in points.items()],
            )

    def roll_up(self, until: int, bucket: int) -> int:
        """Average whole buckets of samples older than `until` into rollups.

        Returns the number of rollup rows written. Buckets already rolled up
        are recomputed, which is harmless and keeps this idempotent.
        """
        start = int(self.get_meta("rollup_until") or 0)
        until -= until % bucket
        if until <= start:
            return 0
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT OR REPLACE INTO rollups (node, series, ts, avg, min, max, n) "
                "SELECT node, series, (ts / ?) * ?, AVG(value), MIN(value), MAX(value), COUNT(*) "
                "FROM samples WHERE ts >= ? AND ts < ? GROUP BY node, series, ts / ?",
                (bucket, bucket, start, until, bucket),
            )
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('rollup_until', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(until),),
            )
        return cur.rowcount

    def prune(self, samples_before: int, rollups_before: int, outages_before: float) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM samples WHERE ts < ?", (samples_before,))
            conn.execute("DELETE FROM rollups WHERE ts < ?", (rollups_before,))
            conn.execute(
                "DELETE FROM outages WHERE ended_at IS NOT NULL AND ended_at < ?", (outages_before,)
            )

    def series(
        self, name: str, since: int, step: int, rolled: bool = False
    ) -> dict[str, list[tuple[int, float]]]:
        """Points per series since `since`, averaged into `step`-second buckets."""
        table, column = ("rollups", "avg") if rolled else ("samples", "value")
        sql = (
            f"SELECT series, (ts / ?) * ? AS t, AVG({column}) AS v FROM {table} "
            "WHERE node = ? AND ts >= ?"
        )
        args: list[Any] = [step, step, name, since]
        sql += " GROUP BY series, t ORDER BY series, t"
        out: dict[str, list[tuple[int, float]]] = {}
        with self._lock:
            for r in self._conn.execute(sql, args):
                out.setdefault(r["series"], []).append((r["t"], round(r["v"], 2)))
        return out

    def series_max(self, name: str, series: str) -> float | None:
        """Highest value ever kept for a series (samples and rollups)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(m) AS m FROM ("
                " SELECT MAX(value) AS m FROM samples WHERE node = ? AND series = ?"
                " UNION ALL SELECT MAX(max) FROM rollups WHERE node = ? AND series = ?)",
                (name, series, name, series),
            ).fetchone()
        return row["m"] if row and row["m"] is not None else None

    # --- widgets -------------------------------------------------------------

    def widget_configs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {r["item"]: dict(r) for r in self._conn.execute("SELECT * FROM widget_config")}

    def set_widget_config(self, item: str, url: str | None, secret: str | None, insecure_tls: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO widget_config (item, url, secret, insecure_tls, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(item) DO UPDATE SET url = excluded.url, secret = excluded.secret, "
                "insecure_tls = excluded.insecure_tls, updated_at = excluded.updated_at",
                (item, url, secret, int(insecure_tls), time.time()),
            )

    def delete_widget_config(self, item: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM widget_config WHERE item = ?", (item,))
        return cur.rowcount == 1

    # --- outages -------------------------------------------------------------

    def open_outage(self, name: str, started_at: float) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO outages (node, source, started_at) VALUES (?, 'hub', ?)", (name, started_at)
            )
        return int(cur.lastrowid)

    def close_outage(self, outage_id: int, ended_at: float) -> None:
        with self._lock:
            self._conn.execute("UPDATE outages SET ended_at = ? WHERE id = ?", (ended_at, outage_id))

    def open_outages(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outages WHERE source = 'hub' AND ended_at IS NULL"
            ).fetchall()
        return {r["node"]: dict(r) for r in rows}

    def add_agent_outages(self, name: str, outages: list[tuple[float, float, str]]) -> int:
        added = 0
        with self.transaction() as conn:
            for start, end, local in outages:
                exists = conn.execute(
                    "SELECT 1 FROM outages WHERE node = ? AND source = 'agent' AND started_at = ?",
                    (name, start),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    "INSERT INTO outages (node, source, started_at, ended_at, local_network) "
                    "VALUES (?, 'agent', ?, ?, ?)",
                    (name, start, end, local),
                )
                added += 1
        return added

    def list_outages(self, name: str | None = None, since: float = 0, limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM outages WHERE (ended_at IS NULL OR ended_at >= ?)"
        args: list[Any] = [since]
        if name:
            sql += " AND node = ?"
            args.append(name)
        sql += " ORDER BY started_at DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]
