# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update jobs, metric history and widget settings."""

from __future__ import annotations

import json
import time
from typing import Any

from .base import Store


class HistoryMixin(Store):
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
