# SPDX-License-Identifier: AGPL-3.0-or-later
"""Named actions: Wake-on-LAN through a node's executor."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from ops_hub import actions
from ops_hub.models import ActionBody

KEY = "opsn_test-key"


class WakeAgent:
    def __init__(self, state, answer=None):
        self.state, self.answer, self.sent = state, answer or {"status": "done"}, []

    async def send_json(self, msg):
        payload = json.loads(base64.b64decode(msg["envelope"]["payload"]))
        self.sent.append(payload)
        answer = {**self.answer, "id": payload["id"], "command": payload["command"]}
        asyncio.get_running_loop().call_soon(self.state.commands.resolve, msg["request"], answer)


def _nodes(state, *names):
    for i, n in enumerate(names):
        state.db.add_node(n, f"{KEY}-{i}")
        state.db.set_agent_info(n, {"executor": True})


def _wake(state, senders=("node-a", "node-b")):
    return actions.put_action(state.db, ActionBody(name="Wake desktop", mac="AA-BB-CC-00-11-22",
                                                    broadcast="192.168.0.255", senders=list(senders)).model_dump())


def test_validation():
    assert actions.parse_mac(" AA-bb-CC-00-11-22 ") == "aa:bb:cc:00:11:22"
    for bad in ("aa:bb", "ff:ff:ff:ff:ff:ff", "aabbcc001122"):
        with pytest.raises(ValueError):
            actions.parse_mac(bad)
    assert actions.check_broadcast("255.255.255.255") == "255.255.255.255"
    for bad in ("8.8.8.8", "example.internal", "::1"):
        with pytest.raises(ValueError):
            actions.check_broadcast(bad)


def test_signed_wake_goes_to_the_first_online_sender(state):
    _nodes(state, "node-a", "node-b")
    action = _wake(state)
    assert action["id"] == "wake-desktop" and action["mac"] == "aa:bb:cc:00:11:22"
    agent = WakeAgent(state)
    state.connections["node-b"] = agent  # node-a is offline
    entry = asyncio.run(actions.run(state, "wake-desktop", who="test"))
    assert entry["status"] == "done" and entry["node"] == "node-b"
    p = agent.sent[0]
    assert p["command"] == "wake" and p["container"] == "" and p["node"] == "node-b"
    assert p["wake"] == {"mac": "aa:bb:cc:00:11:22", "broadcast": "192.168.0.255"}
    assert actions.runs(state.db)[0]["status"] == "done"
    pub = actions.public(action, state, full=False)
    assert pub["available"] and "mac" not in pub and pub["last_run"]["node"] == "node-b"


def test_failure_falls_through_and_is_recorded(state):
    _nodes(state, "node-a", "node-b")
    _wake(state)
    state.connections["node-a"] = WakeAgent(state, {"status": "failed", "error": "network is unreachable"})
    state.connections["node-b"] = WakeAgent(state)
    assert asyncio.run(actions.run(state, "wake-desktop", who="test"))["node"] == "node-b"
    state.connections.pop("node-b")
    entry = asyncio.run(actions.run(state, "wake-desktop", who="test"))
    assert entry["status"] == "failed" and "unreachable" in entry["error"]


def test_nobody_can_send(state):
    _nodes(state, "node-a")
    action = _wake(state, ["node-a"])
    entry = asyncio.run(actions.run(state, action["id"], who="test"))
    assert entry["status"] == "failed" and "offline" in entry["error"]
    assert not actions.public(action, state)["available"]


def test_standby_never_runs_actions(make_state):
    standby = make_state(role="standby")
    _nodes(standby, "node-a")
    _wake(standby, ["node-a"])
    standby.connections["node-a"] = WakeAgent(standby)
    with pytest.raises(actions.ActionError, match="standby"):
        asyncio.run(actions.run(standby, "wake-desktop", who="test"))


def test_api(admin, state):
    _nodes(state, "node-a")
    body = {"name": "Wake desktop", "mac": "aa:bb:cc:00:11:22", "senders": ["node-a"]}
    r = admin.put("/api/v1/actions", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["broadcast"] == "255.255.255.255" and r.json()["available"] is False
    assert admin.put("/api/v1/actions", json={**body, "senders": ["node-x"]}).status_code == 422
    assert admin.put("/api/v1/actions", json={**body, "broadcast": "8.8.8.8"}).status_code == 422
    assert admin.put("/api/v1/actions", json={**body, "id": "nope"}).status_code == 404
    r = admin.put("/api/v1/actions", json={**body, "id": "wake-desktop", "name": "Wake PC"})
    assert r.json()["name"] == "Wake PC"
    got = admin.get("/api/v1/actions").json()
    assert [a["id"] for a in got["actions"]] == ["wake-desktop"] and got["writable"]
    run = admin.post("/api/v1/actions/wake-desktop/run")
    assert run.status_code == 200 and run.json()["status"] == "failed"
    assert admin.post("/api/v1/actions/nope/run").status_code == 404
    assert admin.delete("/api/v1/actions/wake-desktop").json() == {"ok": True}
    assert admin.delete("/api/v1/actions/wake-desktop").status_code == 404


def test_api_needs_login(web):
    assert web.get("/api/v1/actions").status_code == 401
    assert web.post("/api/v1/actions/x/run").status_code == 401
