# SPDX-License-Identifier: AGPL-3.0-or-later
"""Disk space alerts: a node's disk is nearly full, critically full, or
filling up fast.

Works from the disk list each agent already reports (used space as `df`
shows it, so space reserved for root counts as used) and the hourly
forecast (forecast.py). Each disk alerts once per level it climbs to, and
again only after it has dropped back below CLEAR_BELOW. What is tracked
lives in memory only: after a hub restart a disk that is still full alerts
once more, which is the reminder you want.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Matches the dashboard's "nearly full" (web/src/layout.ts).
WARN_AT = 90.0
CRITICAL_AT = 97.0
CLEAR_BELOW = 85.0
# A disk that the forecast says is full within this many days is "filling
# fast", whatever its level now; it clears once the forecast is past
# FAST_CLEAR_DAYS or gone.
FAST_DAYS = 3.0
FAST_CLEAR_DAYS = 7.0


def disk_name(node: Any, mount: str) -> str:
    """The owner's name for a disk, else its mount point."""
    names = ((getattr(node, "prefs", None) or {}).get("names")) or {}
    return names.get(f"disk:{mount}") or mount


def level(percent: float) -> int:
    if percent >= CRITICAL_AT:
        return 2
    if percent >= WARN_AT:
        return 1
    return 0


def gb(n: float) -> str:
    return f"{n / 1e9:.0f} GB" if n >= 10e9 else f"{n / 1e9:.1f} GB"


@dataclass
class Event:
    node: str
    disk: str
    kind: str  # "full", "critical" or "fast"
    title: str
    detail: str


@dataclass
class DiskWatch:
    # (node, mount) → level alerted (1 nearly full, 2 critical)
    levels: dict[tuple[str, str], int] = field(default_factory=dict)
    # (node, mount) of disks alerted as filling fast
    fast: set[tuple[str, str]] = field(default_factory=set)

    def step(self, node: Any, forecast: dict[str, float] | None, label: str | None = None) -> list[Event]:
        """Look at one online node's disks; return the alerts to send, which
        call the node `label`."""
        label = label or node.name
        out: list[Event] = []
        forecast = forecast or {}
        seen: set[str] = set()
        for d in (node.metrics or {}).get("disks") or []:
            mount, pct = d.get("mount"), d.get("percent")
            if not mount or not isinstance(pct, (int, float)):
                continue
            seen.add(mount)
            key, name = (node.name, mount), disk_name(node, mount)
            total, used = float(d.get("total") or 0), float(d.get("used") or 0)
            free = f" ({gb(max(total - used, 0))} free of {gb(total)})" if total else ""
            had, now = self.levels.get(key, 0), level(float(pct))
            if now > had:
                self.levels[key] = now
                kind = "critical" if now == 2 else "full"
                word = "critically full" if now == 2 else "nearly full"
                detail = f"{name} is at {pct:.0f} %{free}."
                if now == 2:
                    detail += " Containers and Ops itself stop working when it is completely full."
                out.append(Event(node.name, name, kind, f"{name} on {label} is {word}", detail))
            elif had and pct < CLEAR_BELOW:
                del self.levels[key]
            days = forecast.get(mount)
            if days is not None and days <= FAST_DAYS and key not in self.fast:
                self.fast.add(key)
                if self.levels.get(key, 0) < 2:  # a critical alert already says enough
                    out.append(Event(node.name, name, "fast", f"{name} on {label} is filling up fast",
                                     f"At this rate it is full in about {max(days, 0):.1f} days; now {pct:.0f} %{free}."))
            elif key in self.fast and (days is None or days > FAST_CLEAR_DAYS):
                self.fast.discard(key)
        # Disks no longer reported (unmounted) start afresh.
        for key in [k for k in self.levels if k[0] == node.name and k[1] not in seen]:
            del self.levels[key]
        self.fast -= {k for k in self.fast if k[0] == node.name and k[1] not in seen}
        return out


def live_disks(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Disks at WARN_AT or more on online nodes, for the header badge and
    the Alerts page."""
    out = []
    for n in nodes:
        if not n.get("online"):
            continue
        names = (n.get("prefs") or {}).get("names") or {}
        for d in (n.get("metrics") or {}).get("disks") or []:
            pct = d.get("percent")
            if not isinstance(pct, (int, float)) or pct < WARN_AT:
                continue
            mount = d.get("mount") or ""
            out.append({
                "kind": "disk_full",
                "severity": "critical" if pct >= CRITICAL_AT else "warning",
                "node": n["name"],
                "disk": names.get(f"disk:{mount}") or mount,
                "value": pct,
            })
    return out
