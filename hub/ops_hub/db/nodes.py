# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nodes, their snapshots, and outage history."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from .base import Store
from .schema import hash_key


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


class NodesMixin(Store):
    def node_label(self, name: str) -> str:
        """The name to show for a node: the one the owner gave its tile,
        else its id. Only for text people read; keys, commands and logs
        keep the id."""
        return self.node_labels().get(name, name)

    def node_labels(self) -> dict[str, str]:
        """{node id: name to show} for the nodes the owner has named."""
        overrides = (self.get_setting("layout") or {}).get("overrides") or {}
        return {
            key.removeprefix("node:"): title
            for key, o in overrides.items()
            if key.startswith("node:") and (title := (o.get("title") or "").strip())
        }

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
