# SPDX-License-Identifier: AGPL-3.0-or-later
"""Disk-full forecasts from the stored used-space history."""

from __future__ import annotations

from ops_hub import forecast
from ops_hub import metrics as history

GB = 1_000_000_000


def test_straight_line():
    now = 30 * 86400
    # 1 GB a day for 3 days, 10 GB free: 10 days.
    points = [(now - 3 * 86400 + h * 3600, 50 * GB + h * GB / 24) for h in range(73)]
    used = points[-1][1]
    assert forecast.days_to_full(points, used + 10 * GB, used, now) == 10.0


def test_no_forecast_without_growth_or_history():
    now = 30 * 86400
    flat = [(now - 3 * 86400 + h * 3600, 50 * GB) for h in range(73)]
    assert forecast.days_to_full(flat, 100 * GB, 50 * GB, now) is None
    shrinking = [(t, v - i * GB / 24) for i, (t, v) in enumerate(flat)]
    assert forecast.days_to_full(shrinking, 100 * GB, 47 * GB, now) is None
    short = flat[:20]  # under two days
    assert forecast.days_to_full([(t, v + i) for i, (t, v) in enumerate(short)], 100 * GB, 50 * GB, now) is None
    slow = [(t, v + i) for i, (t, v) in enumerate(flat)]  # 24 bytes a day: centuries
    assert forecast.days_to_full(slow, 100 * GB, 50 * GB, now) is None


def test_from_stored_history(state, admin):
    from .test_health import KEY, _metrics

    state.db.add_node("node-a", KEY)
    start = 1_700_000_000
    for h in range(0, 96):  # four days, hourly, 1 GB a day
        used = 40 * GB + h * GB // 24
        disks = [{"mount": "/srv/data", "device": "/dev/sdb1", "fs_type": "ext4",
                  "total": 100 * GB, "used": used, "percent": used / GB}]
        history.record(state.db, "node-a", _metrics(disks=disks), now=start + h * 3600)
    now = start + 96 * 3600
    history.maintain(state.db, now)
    days = forecast.all_nodes(state.db, now)["node-a"]["/srv/data"]
    assert 55 < days < 65  # about 60 GB free at 1 GB a day
    state.forecasts = {"node-a": {"/srv/data": days}}
    node = admin.get("/api/v1/dashboard").json()["nodes"][0]
    assert node["disk_forecast"] == {"/srv/data": days}
