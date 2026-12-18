# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nightly copies of the hub's database.

Each hub keeps its own: once a day (after OPS_BACKUP_HOUR, hub local time)
it copies ops.db with SQLite's backup API, which gives a consistent copy of
a database in use, into `backups/` in its data directory, and keeps the
newest OPS_BACKUP_KEEP copies (7 by default; 0 turns backups off). A
standby copies the primary's setup, but it copies a bad change too; these
copies let you go back a few days.

A copy holds the layout, settings, node registrations, history and widget
credentials (still encrypted with the widget secrets key, which is not in
the copy). To restore one, stop the hub, put the copy in place of ops.db,
and start the hub again (see "Restoring a backup" in the deploy guide).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("ops.backups")

NAME = re.compile(r"^ops-(\d{4}-\d{2}-\d{2})\.db$")
DIR = "backups"
# Retry this long after a failed backup.
RETRY = 3600.0


def folder(data_dir: Path) -> Path:
    return data_dir / DIR


def list_backups(data_dir: Path) -> list[dict[str, Any]]:
    """Newest first: name, size in bytes and when it was made."""
    d = folder(data_dir)
    if not d.is_dir():
        return []
    out = []
    for p in d.iterdir():
        if NAME.match(p.name) and p.is_file():
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "created_at": st.st_mtime})
    return sorted(out, key=lambda b: b["name"], reverse=True)


def path_of(data_dir: Path, name: str) -> Path | None:
    """The file for a backup name, or None if there is no such backup."""
    if not NAME.match(name):
        return None
    p = folder(data_dir) / name
    return p if p.is_file() else None


def make_backup(conn: sqlite3.Connection, data_dir: Path, keep: int, now: float | None = None) -> Path:
    """Copy the database through SQLite's backup API, then drop the oldest
    copies beyond `keep`. Writes to a temporary file first, so a power cut
    never leaves a half-written copy under a backup's name."""
    now = time.time() if now is None else now
    d = folder(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    name = f"ops-{time.strftime('%Y-%m-%d', time.localtime(now))}.db"
    final = d / name
    tmp = d / f".{name}.tmp"
    tmp.unlink(missing_ok=True)
    dest = sqlite3.connect(tmp)
    try:
        conn.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
    finally:
        dest.close()
    os.chmod(tmp, 0o600)
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    os.replace(tmp, final)
    os.utime(final, (now, now))
    for old in list_backups(data_dir)[keep:]:
        (d / old["name"]).unlink(missing_ok=True)
    return final


class Backups:
    """Makes the daily copy; the monitor calls tick() every few seconds."""

    def __init__(self, state: Any, keep: int, hour: int):
        self.state = state
        self.keep = keep
        self.hour = hour
        self.last_try = 0.0
        self.error: str | None = None
        self.running = False

    def due(self, now: float) -> bool:
        if self.keep <= 0 or self.running or now - self.last_try < RETRY:
            return False
        if time.localtime(now).tm_hour < self.hour:
            return False
        today = f"ops-{time.strftime('%Y-%m-%d', time.localtime(now))}.db"
        newest = list_backups(self.state.settings.data_dir)
        return not newest or newest[0]["name"] != today

    def run(self, now: float | None = None) -> Path | None:
        now = time.time() if now is None else now
        self.last_try, self.running = now, True
        db = self.state.db
        try:
            with db._lock:  # noqa: SLF001 - the copy reads through the hub's own connection
                path = make_backup(db._conn, self.state.settings.data_dir, self.keep, now)  # noqa: SLF001
            self.error = None
            log.info("database backed up to %s", path)
            return path
        except (OSError, sqlite3.Error) as exc:
            self.error = str(exc)[:200]
            log.warning("database backup failed: %s", exc)
            return None
        finally:
            self.running = False

    def status(self) -> dict[str, Any]:
        return {"keep": self.keep, "hour": self.hour, "error": self.error,
                "backups": list_backups(self.state.settings.data_dir)}
