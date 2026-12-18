# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nightly database backups."""

from __future__ import annotations

import sqlite3
import time

import pytest

from ops_hub.backups import list_backups, path_of
from ops_hub.config import ConfigError, Settings

DAY = 86400


def _at(hour: int, day: int = 10) -> float:
    return time.mktime((2026, 12, day, hour, 30, 0, 0, 0, -1))


def test_backup_is_a_consistent_copy(state):
    state.db.set_setting("layout", {"groups": [{"id": "g", "title": "Mine", "items": []}]})
    path = state.backups.run(now=_at(4))
    assert path is not None and path.name == "ops-2026-12-10.db"
    copy = sqlite3.connect(path)
    value = copy.execute("SELECT value FROM settings WHERE key = 'layout'").fetchone()[0]
    copy.close()
    assert "Mine" in value
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_once_a_day_after_the_hour_and_only_the_newest_kept(make_state):
    state = make_state(backup_keep=3)
    b = state.backups
    assert not b.due(_at(2))  # before 03:00
    assert b.due(_at(3))
    for day in range(10, 16):
        b.last_try = 0
        assert b.due(_at(4, day))
        b.run(now=_at(4, day))
        b.last_try = 0
        assert not b.due(_at(23, day))  # already made today
    names = [x["name"] for x in list_backups(state.settings.data_dir)]
    assert names == ["ops-2026-12-15.db", "ops-2026-12-14.db", "ops-2026-12-13.db"]


def test_off_with_keep_zero(make_state):
    state = make_state(backup_keep=0)
    assert not state.backups.due(_at(12))


def test_api_list_make_and_download(state, admin, web):
    assert admin.get("/api/v1/backups").json()["backups"] == []
    made = admin.post("/api/v1/backups").json()["backups"]
    assert len(made) == 1
    name = made[0]["name"]
    r = admin.get(f"/api/v1/backups/{name}")
    assert r.status_code == 200 and r.content.startswith(b"SQLite format 3")
    assert admin.get("/api/v1/backups/..%2Fops.db").status_code == 404
    assert admin.get("/api/v1/backups/ops.db").status_code == 404
    assert path_of(state.settings.data_dir, "../ops.db") is None


def test_settings():
    assert Settings.from_env({}).backup_keep == 7
    assert Settings.from_env({"OPS_BACKUP_KEEP": "0", "OPS_BACKUP_HOUR": "23"}).backup_hour == 23
    for bad in ({"OPS_BACKUP_KEEP": "-1"}, {"OPS_BACKUP_HOUR": "24"}, {"OPS_BACKUP_KEEP": "lots"}):
        with pytest.raises(ConfigError):
            Settings.from_env(bad)
