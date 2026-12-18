# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service checks: each running container's web address, once a minute."""

from __future__ import annotations

import time

import pytest

from ops_hub import httpget
from ops_hub.config import ConfigError, Settings
from ops_hub.servicecheck import ServiceChecks, targets


def _node(state, containers):
    state.db.add_node("node-a", "key-a", address="192.0.2.10")
    state.db.touch_node("node-a")
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": containers})


def _web(name="web", port=8096, state_="running", **extra):
    return {"id": name, "name": name, "image": "example/app:1", "state": state_, "status": "Up", "labels": {},
            "ports": [{"private": port, "public": port, "type": "tcp", "ip": "0.0.0.0"}], **extra}


def ok(ms=12):
    return httpget.Response(200, b"", ms)


def fail(status=0):
    return httpget.Response(status, b"", 5000, None if status else "connection refused")


def test_targets_are_running_containers_with_an_address(state):
    _node(state, [_web(), _web("stopped", 8097, state_="exited"), _web("db", 0) | {"ports": []}])
    found = targets(state)
    assert [(t[1], t[2], t[3]) for t in found] == [("node-a", "web", "http://192.0.2.10:8096")]


def test_tile_url_set_by_the_owner_wins(state):
    _node(state, [_web()])
    key = targets(state)[0][0]
    state.db.set_setting("layout", {"overrides": {key: {"url": "https://media.example.internal"}}})
    assert targets(state)[0][3] == "https://media.example.internal"


def test_down_after_three_failures_only_once_it_answered(state):
    _node(state, [_web()])
    answers = iter([fail(), fail(), fail(), fail(), ok(), fail(), fail(), fail(502), fail(), ok(30)])
    sc = ServiceChecks(state, probe=lambda url: next(answers))
    # Never answered yet: not shown, never "down".
    for i in range(4):
        assert sc.check(now=i) == []
    assert sc.view() == {}
    assert sc.check(now=4) == []
    assert list(sc.view().values())[0]["ok"] is True
    assert sc.check(now=5) == [] and sc.check(now=6) == []
    changes = sc.check(now=7)
    assert len(changes) == 1 and not changes[0].up and "HTTP 502" in changes[0].detail
    assert list(sc.view().values())[0] == {"ok": False, "status": 502, "ms": 5000, "error": None,
                                           "checked_at": 7, "down_since": 7}
    assert sc.check(now=8) == []
    back = sc.check(now=9)
    assert len(back) == 1 and back[0].up
    assert list(sc.view().values())[0]["ms"] == 30


def test_login_pages_and_missing_pages_count_as_answering(state):
    _node(state, [_web()])
    for status in (401, 403, 404):
        sc = ServiceChecks(state, probe=lambda url, s=status: httpget.Response(s, b"", 5))
        sc.check(now=0)
        assert list(sc.view().values())[0]["ok"] is True


def test_stopped_containers_are_forgotten(state):
    _node(state, [_web()])
    sc = ServiceChecks(state, probe=lambda url: ok())
    sc.check(now=0)
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": [_web(state_="exited")]})
    sc.check(now=60)
    assert sc.results == {}


def test_dashboard_carries_the_results(state, admin):
    _node(state, [_web()])
    state.services.probe = lambda url: ok(42)
    state.services.check(now=0)
    services = admin.get("/api/v1/dashboard").json()["services"]
    assert list(services.values())[0]["ms"] == 42


def test_can_be_turned_off():
    assert Settings.from_env({"OPS_SERVICE_CHECKS": "off"}).service_checks is False
    assert Settings.from_env({}).service_checks is True
    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_SERVICE_CHECKS": "sometimes"})
