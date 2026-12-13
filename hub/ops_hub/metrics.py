# SPDX-License-Identifier: AGPL-3.0-or-later
"""Metrics history and the combined temperature and fan chart.

Agents send a reading about every 30 seconds. The hub keeps every sample
for 48 hours and 5-minute averages for 30 days. Timestamps come from the
hub's clock, so a node with a wrong clock can't scramble its history.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .db import Database, NodeRow

SAMPLE_GRANULARITY = 10  # seconds; one stored sample per series per bucket
# Charts never use buckets finer than the agents' default send interval, so
# consecutive readings join up instead of looking like gaps.
MIN_CHART_STEP = 30
ROLLUP_BUCKET = 300
KEEP_SAMPLES = 48 * 3600
KEEP_ROLLUPS = 30 * 86400
KEEP_OUTAGES = 365 * 86400
MAX_POINTS = 600  # per series in one chart response

WINDOWS = {"2h": 2 * 3600, "24h": 86400, "48h": 2 * 86400, "7d": 7 * 86400, "30d": 30 * 86400}
DEFAULT_WINDOW = "2h"

# Throttle or critical points when the sensor reports none (°C).
DEFAULT_TEMP_MAX = {"arm64": 85.0, "arm": 85.0}
FALLBACK_TEMP_MAX = 100.0

_CPU_SENSOR = re.compile(r"package id 0|tctl|tdie|cpu|core|soc|k10temp|coretemp", re.I)


def series_name(kind: str, label: str) -> str:
    return f"{kind}:{label[:64]}"


def points_from(metrics: dict[str, Any]) -> dict[str, float]:
    """The values worth a history: CPU, memory, every temperature and fan,
    and each disk's used space (for the forecast, not charted)."""
    points: dict[str, float] = {}
    if metrics.get("cpu") is not None:
        points["cpu"] = float(metrics["cpu"])
    if metrics.get("mem_percent") is not None:
        points["mem"] = float(metrics["mem_percent"])
    for t in metrics.get("temps", []):
        points[series_name("temp", t["label"])] = float(t["value"])
    for f in metrics.get("fans", []):
        points[series_name("fan", f["label"])] = float(f["value"])
    for d in metrics.get("disks", []):
        if d.get("mount") and d.get("used") is not None:
            points[series_name("disk", str(d["mount"]))] = float(d["used"])
    return points


def record(db: Database, node: str, metrics: dict[str, Any], now: float | None = None) -> None:
    now = time.time() if now is None else now
    ts = int(now) - int(now) % SAMPLE_GRANULARITY
    db.store_metrics(node, metrics, points_from(metrics), ts)


def maintain(db: Database, now: float | None = None) -> None:
    """Roll up finished 5-minute buckets and drop expired history."""
    now = int(time.time() if now is None else now)
    db.roll_up(now - ROLLUP_BUCKET, ROLLUP_BUCKET)
    db.prune(now - KEEP_SAMPLES, now - KEEP_ROLLUPS, now - KEEP_OUTAGES)


def hidden_labels(node: NodeRow, kind: str) -> set[str]:
    """Sensors ("temps") or fans ("fans") the owner switched off for this node."""
    return set((node.prefs or {}).get(f"hidden_{kind}") or [])


def shown(node: NodeRow, kind: str) -> list[dict[str, Any]]:
    """The node's temperature sensors or fans that are switched on."""
    off = hidden_labels(node, kind)
    return [x for x in (node.metrics or {}).get(kind) or [] if x.get("label") not in off]


def primary_temp(node: NodeRow) -> dict[str, Any] | None:
    """The temperature shown on the tile, charted and used for alerts: the
    chosen sensor, or the one that looks most like the CPU. Sensors switched
    off are never used."""
    temps = shown(node, "temps")
    if not temps:
        return None
    chosen = (node.prefs or {}).get("temp_sensor")
    for t in temps:
        if t["label"] == chosen:
            return t
    for t in temps:
        if _CPU_SENSOR.search(t["label"]):
            return t
    return temps[0]


def temp_max(node: NodeRow, sensor: dict[str, Any] | None) -> tuple[float, str]:
    """Scale for the temperature line, and where it came from."""
    prefs = node.prefs or {}
    if prefs.get("temp_max"):
        return float(prefs["temp_max"]), "set"
    arch = ((node.snapshot or {}).get("host") or {}).get("arch", "")
    default = DEFAULT_TEMP_MAX.get(arch)
    if sensor and sensor.get("max"):
        reported = float(sensor["max"])
        # Single-board computers often report a shutdown point (for example
        # 110 °C on a Raspberry Pi) well above where they start throttling.
        if default is None or reported <= default:
            return reported, "sensor"
    return default or FALLBACK_TEMP_MAX, "default"


def fan_max(db: Database, node: NodeRow, fan: dict[str, Any]) -> tuple[float | None, str]:
    """Scale for one fan line. Linux doesn't report rated speeds, so until the
    owner sets one, use the source's own maximum or the highest seen."""
    configured = ((node.prefs or {}).get("fan_max") or {}).get(fan["label"])
    if configured:
        return float(configured), "set"
    if fan.get("max"):
        return float(fan["max"]), "source"
    seen = db.series_max(node.name, series_name("fan", fan["label"]))
    return (seen if seen and seen > 0 else None), "highest_seen"


def chart(db: Database, node: NodeRow, window: str, now: float | None = None) -> dict[str, Any]:
    now = int(time.time() if now is None else now)
    span = WINDOWS[window]
    rolled = span > KEEP_SAMPLES
    resolution = ROLLUP_BUCKET if rolled else SAMPLE_GRANULARITY
    step = max(ROLLUP_BUCKET if rolled else MIN_CHART_STEP, -(-span // MAX_POINTS))
    step -= step % resolution
    since = now - span
    data = db.series(node.name, since, step, rolled=rolled)

    sensor = primary_temp(node)
    tmax, tmax_source = temp_max(node, sensor)
    temp = None
    if sensor:
        temp = {
            "label": sensor["label"],
            "current": sensor["value"],
            "max": tmax,
            "max_source": tmax_source,
            "points": data.get(series_name("temp", sensor["label"]), []),
        }
    fans = []
    for f in shown(node, "fans"):
        fmax, fmax_source = fan_max(db, node, f)
        if fmax is None and not f.get("value"):
            # Never seen turning: a header with no fan on it. Chart settings
            # still lists it.
            continue
        fans.append(
            {
                "label": f["label"],
                "unit": f.get("unit", "rpm"),
                "current": f["value"],
                "max": fmax,
                "max_source": fmax_source,
                "points": data.get(series_name("fan", f["label"]), []),
            }
        )
    return {
        "node": node.name,
        "window": window,
        "since": since,
        "until": now,
        "step": step,
        "temp": temp,
        "fans": fans,
        "cpu": data.get("cpu", []),
        "mem": data.get("mem", []),
        # Everything the node reports, switched on or off, for Chart settings.
        "sensors": [t["label"] for t in (node.metrics or {}).get("temps") or []],
        "all_fans": [{"label": f["label"], "unit": f.get("unit", "rpm")} for f in (node.metrics or {}).get("fans") or []],
    }
