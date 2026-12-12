# SPDX-License-Identifier: AGPL-3.0-or-later
"""Choosing which kinds of ntfy notification are sent, and the update
notifications."""

from __future__ import annotations

import asyncio

from ops_hub import update_alerts
from ops_hub.ntfy import KINDS, KINDS_SETTING, Notifier
from ops_hub.updates import SETTING as RESULTS

from .test_policies import VERSIONED, _setup


class Recorder(Notifier):
    """A configured notifier that records instead of posting."""

    def __init__(self, choices=None):
        super().__init__("https://ntfy.example.internal", "topic", None, choices=choices)
        object.__setattr__(self, "sent", [])

    def send_sync(self, title, message, priority="default", tags=None):
        self.sent.append(title)
        return True


def test_kinds_api(state, admin):
    kinds = admin.get("/api/v1/alerts").json()["kinds"]
    assert [k["id"] for k in kinds] == [k for k, _, _ in KINDS]
    on = {k["id"]: k["on"] for k in kinds}
    assert on["nodes"] and on["findings"] and not on["updates"] and not on["majors"]

    r = admin.put("/api/v1/alerts/kinds", json={"kinds": {"nodes": False, "updates": True}})
    assert r.status_code == 200, r.text
    on = {k["id"]: k["on"] for k in r.json()}
    assert not on["nodes"] and on["updates"] and on["hot"]
    # Kinds left out keep their choice.
    admin.put("/api/v1/alerts/kinds", json={"kinds": {"hot": False}})
    assert state.db.get_setting(KINDS_SETTING) == {"nodes": False, "updates": True, "hot": False}

    assert admin.put("/api/v1/alerts/kinds", json={"kinds": {"nope": True}}).status_code == 422


def test_kinds_need_admin(web):
    assert web.put("/api/v1/alerts/kinds", json={"kinds": {"nodes": False}}).status_code == 401


def test_notifier_skips_kinds_turned_off(state):
    n = Recorder(choices=lambda: state.db.get_setting(KINDS_SETTING))
    state.db.set_setting(KINDS_SETTING, {"nodes": False})
    assert asyncio.run(n.send("node-a is offline", "x", kind="nodes")) is False
    assert asyncio.run(n.send("node-a is running hot", "x", kind="hot")) is True
    assert asyncio.run(n.send("new updates", "x", kind="updates")) is False  # off until turned on
    assert asyncio.run(n.send("Ops test alert", "x")) is True  # no kind: always sent
    assert n.sent == ["node-a is running hot", "Ops test alert"]


def test_update_notifications(state):
    state.notifier = Recorder(choices=lambda: state.db.get_setting(KINDS_SETTING))
    _setup(state)
    # The first check only records what is already waiting.
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent == []

    # A new major version: announced once, only when the kind is on.
    results = state.db.get_setting(RESULTS)
    for e in results["images"].values():
        e["major"] = ["3.0", "2.0"]
    state.db.set_setting(RESULTS, results)
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent == []  # majors are off by default
    waiting, majors = update_alerts.found(state)
    assert len(waiting) == 2 and f"{VERSIONED}|3.0" in majors

    state.db.set_setting(KINDS_SETTING, {"majors": True, "updates": True})
    for e in results["images"].values():
        e["major"] = ["4.0"]
    state.db.set_setting(RESULTS, results)
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent == ["2 new major versions"]
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent == ["2 new major versions"]  # not again

    # A container that now runs another image with an update waiting again.
    snap = state.db.get_node("node-a").snapshot
    snap["containers"][0]["image_id"] = "sha256:app-older"
    state.db.set_snapshot("node-a", snap)
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent[-1] == "1 update waiting"


def test_automatic_policy_is_not_announced(state):
    from ops_hub import policies

    state.notifier = Recorder(choices=lambda: {"updates": True})
    _setup(state, moved=False)
    asyncio.run(update_alerts.notify(state))
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    # The registry now has new images for both tags.
    results = state.db.get_setting(RESULTS)
    for e in results["images"].values():
        e["ids"] = {k: v and v.replace("-old", "-new") for k, v in e["ids"].items()}
    state.db.set_setting(RESULTS, results)
    asyncio.run(update_alerts.notify(state))
    assert state.notifier.sent == ["1 update waiting"]  # web only; app updates itself
