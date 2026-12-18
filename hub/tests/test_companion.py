# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device tokens, the status summary and the event stream."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi.testclient import TestClient

from ops_hub import companion, tokens
from ops_hub.app import create_apps

KEY = "opsn_test-key"


def _node(state):
    state.db.add_node("node-a", KEY)
    state.db.set_snapshot("node-a", {
        "collected_at": time.time(),
        "containers": [
            {"id": "1", "name": "app", "image": "example/app:1.2", "labels": {}, "state": "running",
             "status": "Up 1 hour (healthy)"},
            {"id": "2", "name": "db", "image": "example/db:1", "labels": {}, "state": "running",
             "status": "Up 1 hour (unhealthy)"},
            {"id": "3", "name": "old", "image": "example/old:1", "labels": {}, "state": "exited", "status": "Exited"},
        ],
    })


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_tokens_are_hashed_scoped_and_revocable(admin, state):
    r = admin.post("/api/v1/tokens", json={"name": "Phone"})
    assert r.status_code == 200, r.text
    body = r.json()
    token = body["token"]
    assert token.startswith("opsd_") and body["scopes"] == ["read", "actions"] and body["hint"] == token[-4:]
    stored = json.dumps(state.db.get_setting(tokens.SETTING))
    assert token not in stored and tokens._hash(token) in stored
    listed = admin.get("/api/v1/tokens").json()["tokens"]
    assert listed[0]["name"] == "Phone" and "token" not in listed[0] and "hash" not in listed[0]

    phone = TestClient(create_apps(state)[0])
    assert phone.get("/api/v1/summary").status_code == 401
    assert phone.get("/api/v1/summary", headers=_bearer(token + "x")).status_code == 401
    assert phone.get("/api/v1/summary", headers=_bearer(token)).status_code == 200
    assert phone.get("/api/v1/updates", headers=_bearer(token)).status_code == 403  # no updates scope
    assert phone.get("/api/v1/tokens", headers=_bearer(token)).status_code == 401  # admin only
    assert phone.get("/api/v1/dashboard", headers=_bearer(token)).status_code == 401
    assert admin.get("/api/v1/tokens").json()["tokens"][0]["last_used_at"] is not None

    assert admin.delete(f"/api/v1/tokens/{body['id']}").json() == {"ok": True}
    assert phone.get("/api/v1/summary", headers=_bearer(token)).status_code == 401
    assert admin.delete(f"/api/v1/tokens/{body['id']}").status_code == 404


def test_scopes(admin, state):
    read = admin.post("/api/v1/tokens", json={"name": "Widget", "scopes": ["read"]}).json()["token"]
    upd = admin.post("/api/v1/tokens", json={"name": "Updates", "scopes": ["updates"]}).json()["token"]
    assert admin.post("/api/v1/tokens", json={"name": "x", "scopes": []}).status_code == 422
    assert admin.post("/api/v1/tokens", json={"name": "x", "scopes": ["admin"]}).status_code == 422
    c = TestClient(create_apps(state)[0])
    assert c.post("/api/v1/actions/x/run", headers=_bearer(read)).status_code == 403
    assert c.get("/api/v1/actions", headers=_bearer(read)).status_code == 200
    assert c.get("/api/v1/updates", headers=_bearer(upd)).status_code == 200
    assert c.get("/api/v1/summary", headers=_bearer(upd)).status_code == 403


def test_device_sees_actions_without_mac(admin, state):
    state.db.add_node("node-a", KEY)
    admin.put("/api/v1/actions", json={"name": "Wake desktop", "mac": "aa:bb:cc:00:11:22", "senders": ["node-a"]})
    token = admin.post("/api/v1/tokens", json={"name": "Phone"}).json()["token"]
    c = TestClient(create_apps(state)[0])
    got = c.get("/api/v1/actions", headers=_bearer(token)).json()
    assert got["actions"][0]["name"] == "Wake desktop" and "mac" not in got["actions"][0] and "runs" not in got
    r = c.post("/api/v1/actions/wake-desktop/run", headers=_bearer(token))
    assert r.status_code == 200 and r.json()["by"] == "device Phone"


def test_standby_accepts_tokens_read_only(make_state):
    standby = make_state(role="standby")
    record, token = tokens.create(standby.db, "Phone", ["read", "actions"])
    standby.db.add_node("node-a", KEY)
    from ops_hub import actions
    from ops_hub.models import ActionBody

    actions.put_action(standby.db, ActionBody(name="Wake", mac="aa:bb:cc:00:11:22", senders=["node-a"]).model_dump())
    c = TestClient(create_apps(standby)[0])
    s = c.get("/api/v1/summary", headers=_bearer(token)).json()
    assert s["hub"]["role"] == "standby" and s["hub"]["in_control"] is False
    assert c.post("/api/v1/actions/wake/run", headers=_bearer(token)).status_code == 409


def test_summary(state):
    _node(state)
    s = companion.summary(state, containers=True)
    assert s["hub"]["in_control"] and s["hub"]["term"] == state.db.term
    n = s["nodes"][0]
    assert n["name"] == "node-a"
    assert n["containers"] == {"total": 3, "running": 2, "unhealthy": 1}
    assert {c["name"]: c["health"] for c in n["container_list"]} == {"app": "healthy", "db": "unhealthy", "old": None}
    assert isinstance(s["alerts"], int) and "container_list" not in companion.summary(state)["nodes"][0]


def test_event_stream_sends_on_change(state):
    _node(state)
    calls = {"n": 0}

    async def disconnected():
        calls["n"] += 1
        if calls["n"] == 5:  # something changes while the stream is open
            state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": []})
        return calls["n"] > 8

    async def collect():
        return [chunk async for chunk in companion.events(state, disconnected, every=0.01, heartbeat=0.02)]

    chunks = asyncio.run(collect())
    events = [c for c in chunks if c.startswith("event: summary")]
    assert len(events) == 2
    first = json.loads(events[0].split("data: ", 1)[1])
    assert first["nodes"][0]["containers"]["total"] == 3
    assert json.loads(events[1].split("data: ", 1)[1])["nodes"][0]["containers"]["total"] == 0
    assert any(c.startswith(": keep-alive") for c in chunks)


def test_event_stream_limit(admin, state):
    state.streams.open = companion.MAX_STREAMS
    assert admin.get("/api/v1/events").status_code == 429
