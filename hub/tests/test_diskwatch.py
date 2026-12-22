# SPDX-License-Identifier: AGPL-3.0-or-later
"""Disk space alerts: nearly full, critically full and filling up fast."""

from __future__ import annotations

from types import SimpleNamespace

from ops_hub.dashboard import build_alerts
from ops_hub.diskwatch import DiskWatch

TOTAL = 1_000_000_000_000


def node(*disks, names=None):
    return SimpleNamespace(
        name="node-a",
        prefs={"names": names} if names else {},
        metrics={"disks": [{"mount": m, "percent": p, "total": TOTAL, "used": int(TOTAL * p / 100)} for m, p in disks]},
    )


def kinds(events):
    return [(e.disk, e.kind) for e in events]


def test_alerts_once_per_level_and_rearms_below_clear():
    w = DiskWatch()
    assert w.step(node(("/", 80)), None) == []
    events = w.step(node(("/", 91)), None)
    assert kinds(events) == [("/", "full")]
    assert events[0].title == "/ on node-a is nearly full"
    assert "91 %" in events[0].detail and "90 GB free of 1000 GB" in events[0].detail
    assert w.step(node(("/", 93)), None) == []  # same level: quiet
    events = w.step(node(("/", 99)), None)
    assert kinds(events) == [("/", "critical")]
    assert "critically full" in events[0].title
    assert w.step(node(("/", 99.5)), None) == []
    # Dropping a little doesn't rearm; dropping below 85 % does.
    assert w.step(node(("/", 88)), None) == []
    assert w.step(node(("/", 92)), None) == []
    assert w.step(node(("/", 80)), None) == []
    assert kinds(w.step(node(("/", 91)), None)) == [("/", "full")]


def test_first_look_at_a_full_disk_alerts():
    # A hub restart forgets what it sent: a still-full disk is worth a reminder.
    assert kinds(DiskWatch().step(node(("/", 100)), None)) == [("/", "critical")]


def test_filling_fast_uses_the_forecast_and_the_owners_name():
    w = DiskWatch()
    n = node(("/srv/media", 70), names={"disk:/srv/media": "Media"})
    events = w.step(n, {"/srv/media": 2.4})
    assert kinds(events) == [("Media", "fast")]
    assert "about 2.4 days" in events[0].detail
    assert w.step(n, {"/srv/media": 2.0}) == []
    assert w.step(n, {"/srv/media": 5.0}) == []  # not past 7 days yet: no rearm
    assert w.step(n, {}) == []
    assert kinds(w.step(n, {"/srv/media": 1.0})) == [("Media", "fast")]


def test_alert_uses_the_label_for_the_node():
    title = DiskWatch().step(node(("/", 98)), None, "Attic")[0].title
    assert title.endswith(" on Attic is critically full")


def test_critical_disk_skips_the_filling_fast_alert():
    w = DiskWatch()
    assert kinds(w.step(node(("/", 98)), {"/": 0.5})) == [("/", "critical")]


def test_unmounted_disk_starts_afresh():
    w = DiskWatch()
    w.step(node(("/", 95), ("/mnt/usb", 95)), None)
    w.step(node(("/", 95)), None)
    assert kinds(w.step(node(("/", 95), ("/mnt/usb", 95)), None)) == [("/mnt/usb", "full")]


def test_live_alerts_for_full_disks_on_online_nodes():
    def n(name, online, pct):
        return {"name": name, "online": online, "prefs": {"names": {"disk:/": "System"}}, "temp": None,
                "outages": {"open": None}, "last_seen": 0, "containers": [],
                "metrics": {"disks": [{"mount": "/", "percent": pct}]}}

    alerts = [a for a in build_alerts([n("node-a", True, 98), n("node-b", True, 91), n("node-c", True, 50),
                                       n("node-d", False, 99)]) if a["kind"] == "disk_full"]
    assert [(a["node"], a["disk"], a["severity"]) for a in alerts] == [
        ("node-a", "System", "critical"), ("node-b", "System", "warning")]
