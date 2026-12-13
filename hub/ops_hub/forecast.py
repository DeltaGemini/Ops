# SPDX-License-Identifier: AGPL-3.0-or-later
"""When will a disk be full? A straight line through its used space over
the last two weeks (hourly averages of the stored history).

Worked out by the monitor once an hour and kept in memory, so the dashboard
never pays for it. Disks that aren't growing, have less than two days of
history, or won't fill within a year get no forecast.
"""

from __future__ import annotations

import time
from typing import Any

from .metrics import series_name

WINDOW = 14 * 86400
STEP = 3600
MIN_SPAN = 2 * 86400
MIN_POINTS = 12
HORIZON_DAYS = 365


def days_to_full(points: list[tuple[int, float]], total: float, used: float, now: float) -> float | None:
    """Days until `used` reaches `total` at the trend of `points`
    ((time, used bytes) pairs), or None when it isn't filling up."""
    if total <= 0 or len(points) < MIN_POINTS or points[-1][0] - points[0][0] < MIN_SPAN:
        return None
    n = len(points)
    mean_t = sum(t for t, _ in points) / n
    mean_v = sum(v for _, v in points) / n
    var = sum((t - mean_t) ** 2 for t, _ in points)
    if var == 0:
        return None
    slope = sum((t - mean_t) * (v - mean_v) for t, v in points) / var  # bytes per second
    if slope <= 0:
        return None
    days = (total - used) / slope / 86400
    if days < 0 or days > HORIZON_DAYS:
        return None
    return round(days, 1)


def node_forecast(db: Any, node: Any, now: float) -> dict[str, float]:
    """{mount: days until full} for one node's disks that are filling up."""
    disks = (node.metrics or {}).get("disks") or []
    if not disks:
        return {}
    data = db.series(node.name, int(now - WINDOW), STEP, rolled=True)
    out: dict[str, float] = {}
    for d in disks:
        points = data.get(series_name("disk", str(d.get("mount", ""))))
        days = days_to_full(points or [], float(d.get("total") or 0), float(d.get("used") or 0), now)
        if days is not None:
            out[d["mount"]] = days
    return out


def all_nodes(db: Any, now: float | None = None) -> dict[str, dict[str, float]]:
    now = time.time() if now is None else now
    return {n.name: f for n in db.list_nodes() if (f := node_forecast(db, n, now))}
