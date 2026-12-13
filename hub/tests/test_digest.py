# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daily and weekly ntfy summaries."""

from __future__ import annotations

import asyncio
import datetime as dt
import time

from ops_hub import digest
from ops_hub.ntfy import KINDS_SETTING

from .test_notify_kinds import Recorder
from .test_policies import _setup


def _at(y, m, d, h, mi=0):
    return dt.datetime(y, m, d, h, mi).timestamp()


def test_when_summaries_are_due():
    # 14 December 2026 is a Monday.
    assert digest.due("digest_daily", _at(2026, 12, 14, 8, 1), _at(2026, 12, 13, 8, 0))
    assert not digest.due("digest_daily", _at(2026, 12, 14, 7, 59), _at(2026, 12, 13, 8, 0))
    assert not digest.due("digest_daily", _at(2026, 12, 14, 9, 0), _at(2026, 12, 14, 8, 1))
    assert digest.due("digest_weekly", _at(2026, 12, 14, 8, 5), _at(2026, 12, 7, 8, 0))
    assert not digest.due("digest_weekly", _at(2026, 12, 16, 8, 5), _at(2026, 12, 14, 8, 5))
    assert digest.due("digest_weekly", _at(2026, 12, 16, 8, 5), _at(2026, 12, 10, 8, 0))  # missed Monday


def test_summary_text(state):
    from ops_hub import metrics as history

    from .test_health import _metrics

    _setup(state)
    disks = [{"mount": "/srv/data", "device": "/dev/sdb1", "fs_type": "ext4", "total": 100, "used": 91, "percent": 91.2}]
    history.record(state.db, "node-a", _metrics(disks=disks))
    title, message = digest.build(state, 86400, time.time())
    assert title == "Ops daily summary"
    assert "Nodes: 1 of 1 online." in message
    assert "Updates waiting: 2." in message
    assert "Security findings open:" in message
    assert "Disks nearly full: /srv/data on node-a 91 %." in message


def test_sent_once_and_only_when_turned_on(state):
    state.notifier = Recorder(choices=lambda: state.db.get_setting(KINDS_SETTING))
    _setup(state)
    monday = _at(2026, 12, 14, 8, 30)
    assert asyncio.run(digest.tick(state, monday)) == []  # off by default
    state.db.set_setting(KINDS_SETTING, {"digest_daily": True})
    assert asyncio.run(digest.tick(state, monday)) == []  # turned on: starts from the next slot
    assert asyncio.run(digest.tick(state, monday + 3600)) == []
    tuesday = monday + 86400
    assert asyncio.run(digest.tick(state, tuesday)) == ["digest_daily"]
    assert asyncio.run(digest.tick(state, tuesday + 60)) == []
    assert state.notifier.sent == ["Ops daily summary"]
