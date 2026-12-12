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
    assert entry["status"] == "failed" and ("offline" in entry["error"] or "isn't connected" in entry["error"])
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


# --- shutdown and reboot ------------------------------------------------------


def test_power_actions_need_a_node_and_no_mac():
    with pytest.raises(ValueError):
        ActionBody(name="Reboot", kind="reboot")
    body = ActionBody(name="Reboot", kind="reboot", node="node-a", mac="aa:bb:cc:00:11:22", senders=["node-b"])
    assert body.mac is None and body.senders == [] and body.node == "node-a"
    with pytest.raises(ValueError):
        ActionBody(name="Wake", kind="wake", node="node-a")


def test_reboot_action_goes_to_that_nodes_executor(state):
    _nodes(state, "node-a", "node-b")
    action = actions.put_action(state.db, ActionBody(name="Reboot node-a", kind="reboot", node="node-a").model_dump())
    assert action["node"] == "node-a" and "mac" not in action
    assert not actions.public(action, state)["available"]
    assert "isn't connected" in actions.public(action, state)["why_not"]
    agent = WakeAgent(state, {"status": "done", "note": "rebooting in 5 seconds"})
    state.connections["node-a"] = agent
    state.connections["node-b"] = WakeAgent(state)
    pub = actions.public(action, state, full=False)
    assert pub["available"] and pub["node"] == "node-a"
    entry = asyncio.run(actions.run(state, action["id"], who="test"))
    assert entry["status"] == "done" and entry["node"] == "node-a" and entry["kind"] == "reboot"
    p = agent.sent[0]
    assert p["command"] == "reboot" and p["container"] == "" and p["node"] == "node-a" and "wake" not in p
    assert actions.runs(state.db)[0]["note"] == "rebooting in 5 seconds"


def test_power_refused_by_the_executor_is_recorded(state):
    _nodes(state, "node-a")
    state.connections["node-a"] = WakeAgent(state, {"status": "refused", "error": "power_control is off"})
    entry = asyncio.run(actions.power(state, "node-a", "shutdown", who="test"))
    assert entry["status"] == "refused" and "power_control" in entry["error"]
    assert entry["name"] == "Shut down node-a"


def test_power_needs_an_executor_and_a_hub_in_control(state, make_state):
    state.db.add_node("node-a", f"{KEY}-plain")
    state.connections["node-a"] = WakeAgent(state)
    with pytest.raises(actions.ActionError, match="No executor"):
        asyncio.run(actions.power(state, "node-a", "reboot", who="test"))
    with pytest.raises(actions.ActionError, match="No node"):
        asyncio.run(actions.power(state, "node-x", "reboot", who="test"))
    standby = make_state(role="standby")
    if "node-a" not in {n.name for n in standby.db.list_nodes()}:
        standby.db.add_node("node-a", f"{KEY}-standby")
    standby.db.set_agent_info("node-a", {"executor": True})
    standby.connections["node-a"] = WakeAgent(standby)
    with pytest.raises(actions.ActionError, match="standby"):
        asyncio.run(actions.power(standby, "node-a", "reboot", who="test"))


def test_power_api(admin, state):
    _nodes(state, "node-a")
    assert admin.post("/api/v1/nodes/node-a/power", json={"action": "reboot"}).status_code == 422
    assert admin.post("/api/v1/nodes/node-a/power", json={"action": "halt", "confirm": True}).status_code == 422
    r = admin.post("/api/v1/nodes/node-a/power", json={"action": "reboot", "confirm": True})
    assert r.status_code == 409 and "connected" in r.json()["detail"]
    state.connections["node-a"] = WakeAgent(state, {"status": "done", "note": "shutting down in 5 seconds"})
    r = admin.post("/api/v1/nodes/node-a/power", json={"action": "shutdown", "confirm": True})
    assert r.status_code == 200 and r.json()["status"] == "done" and r.json()["by"].startswith("admin")
    r = admin.put("/api/v1/actions", json={"name": "Reboot node-a", "kind": "reboot", "node": "node-x"})
    assert r.status_code == 422


def test_power_api_needs_login(web):
    assert web.post("/api/v1/nodes/node-a/power", json={"action": "reboot", "confirm": True}).status_code == 401


def test_a_wake_action_can_name_the_node_it_wakes(state):
    _nodes(state, "node-a", "node-b")
    assert actions.wake_for(state, "node-b") is None
    body = ActionBody(name="Wake node-b", mac="aa:bb:cc:00:11:22", senders=["node-a"], node="node-b")
    action = actions.put_action(state.db, body.model_dump())
    assert action["node"] == "node-b" and actions.public(action, state)["node"] == "node-b"
    view = actions.wake_for(state, "node-b")
    assert view == {"action": action["id"], "name": "Wake node-b", "available": False,
                    "why_not": view["why_not"]} and view["why_not"]
    agent = WakeAgent(state)
    state.connections["node-a"] = agent
    assert actions.wake_for(state, "node-b")["available"]
    entry = asyncio.run(actions.wake_node(state, "node-b", who="test"))
    assert entry["status"] == "done" and entry["node"] == "node-a" and entry["kind"] == "wake"
    assert agent.sent[0]["command"] == "wake" and agent.sent[0]["wake"]["mac"] == "aa:bb:cc:00:11:22"
    with pytest.raises(actions.ActionError, match="No Wake-on-LAN action wakes node-a"):
        asyncio.run(actions.wake_node(state, "node-a", who="test"))


def test_wake_from_the_node_api(admin, state):
    _nodes(state, "node-a", "node-b")
    r = admin.post("/api/v1/nodes/node-b/power", json={"action": "wake"})
    assert r.status_code == 409 and "Actions page" in r.json()["detail"]
    r = admin.put("/api/v1/actions", json={"name": "Wake node-b", "mac": "aa:bb:cc:00:11:22",
                                           "senders": ["node-a"], "node": "node-b"})
    assert r.status_code == 200, r.text
    state.connections["node-a"] = WakeAgent(state)
    r = admin.post("/api/v1/nodes/node-b/power", json={"action": "wake"})
    assert r.status_code == 200 and r.json()["status"] == "done"
    node = next(n for n in admin.get("/api/v1/nodes").json() if n["name"] == "node-b")
    assert node["wake"]["available"] and node["wake"]["name"] == "Wake node-b"
