# SPDX-License-Identifier: AGPL-3.0-or-later
"""A daily or weekly summary through ntfy.

Two kinds of notification (see ntfy.KINDS), both off until turned on:
`digest_daily` at 08:00 hub time every day, `digest_weekly` at 08:00 on
Mondays. The hub in control sends them; when each was last sent is kept in
the hub's own `meta` table, so a restart doesn't send one twice and a
standby that takes over doesn't repeat the primary's.

What it says, all from data the hub already holds: nodes online, outages
in the period, updates waiting, new major versions, open security
findings, and disks over DISK_WARN full.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Any

from . import audit
from .dashboard import build_nodes, update_summary
from .timeline import who

log = logging.getLogger("ops.digest")

SENT_META = "digest_sent"
HOUR = 8  # local hub time
DISK_WARN = 85.0
FORECAST_DAYS = 30  # mention disks that will be full within this many days
PERIODS = {"digest_daily": 86400, "digest_weekly": 7 * 86400}


def due(kind: str, now: float, last: float | None) -> bool:
    """Whether the summary of this kind is due: past 08:00 local time today
    (and a Monday for the weekly one) and not sent since then."""
    local = dt.datetime.fromtimestamp(now)
    slot = local.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    if kind == "digest_weekly":
        slot -= dt.timedelta(days=local.weekday())  # this week's Monday
    if local < slot:
        slot -= dt.timedelta(days=7 if kind == "digest_weekly" else 1)
    return last is None or last < slot.timestamp()


def build(state: Any, period: float, now: float) -> tuple[str, str]:
    """(title, message) for the period ending now."""
    nodes = build_nodes(state, now=now, with_widgets=False)
    online = sum(1 for n in nodes if n["online"])
    lines = [f"Nodes: {online} of {len(nodes)} online."]
    offline = [n["display_name"] for n in nodes if not n["online"]]
    if offline:
        lines[-1] += f" Offline: {', '.join(offline)}."

    outages = state.db.list_outages(since=now - period, limit=500)
    hub_rows = [o for o in outages if o.get("source", "hub") == "hub"]
    if hub_rows:
        by: dict[str, int] = {}
        for o in hub_rows:
            by[o["node"]] = by.get(o["node"], 0) + 1
        lines.append("Outages: " + ", ".join(f"{who(state.db, name)} {n}×" for name, n in sorted(by.items())) + ".")
    else:
        lines.append("Outages: none.")

    waiting = update_summary(state, nodes)["waiting"]
    majors = sum(1 for n in nodes for c in n["containers"] if (c.get("update") or {}).get("major"))
    lines.append(f"Updates waiting: {waiting}." + (f" Major versions available: {majors}." if majors else ""))

    found = audit.summary(audit.findings(state, nodes))
    by_sev = found["by_severity"]
    worst = ", ".join(f"{by_sev[s]} {s}" for s in ("critical", "high", "medium") if by_sev.get(s))
    lines.append(f"Security findings open: {found['open']}" + (f" ({worst})." if worst else "."))

    full = []
    for n in nodes:
        for d in (n.get("metrics") or {}).get("disks") or []:
            pct = d.get("percent")
            if isinstance(pct, (int, float)) and pct >= DISK_WARN:
                full.append(f"{d.get('mount')} on {n['display_name']} {pct:.0f} %")
    if full:
        lines.append("Disks nearly full: " + ", ".join(full) + ".")
    soon = sorted(
        (days, mount, state.db.node_label(name))
        for name, disks in (getattr(state, "forecasts", None) or {}).items()
        for mount, days in disks.items()
        if days <= FORECAST_DAYS
    )
    if soon:
        lines.append("Disks filling up: " + ", ".join(f"{m} on {n} in about {d:.0f} days" for d, m, n in soon) + ".")

    title = "Ops daily summary" if period <= 86400 else "Ops weekly summary"
    return title, "\n".join(lines)


def _sent(db: Any) -> dict[str, float]:
    try:
        raw = json.loads(db.get_meta(SENT_META) or "{}")
    except ValueError:
        return {}
    return {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))}


async def tick(state: Any, now: float | None = None) -> list[str]:
    """Send whichever summaries are due and turned on. Returns the kinds sent."""
    now = time.time() if now is None else now
    if not state.writable or not state.notifier.configured:
        return []
    sent = _sent(state.db)
    done = []
    for kind, period in PERIODS.items():
        if not state.notifier.wants(kind):
            continue
        last = sent.get(kind)
        if last is None:
            # Just turned on: start from the next slot rather than sending
            # one straight away.
            sent[kind] = now
            continue
        if not due(kind, now, last):
            continue
        title, message = build(state, period, now)
        sent[kind] = now
        state.db.set_meta(SENT_META, json.dumps(sent))
        await state.notifier.send(title, message, priority="low", tags=["clipboard"], kind=kind)
        done.append(kind)
        log.info("sent the %s", title.lower())
    state.db.set_meta(SENT_META, json.dumps(sent))
    return done
