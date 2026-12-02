# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import time

import pytest
from starlette.websockets import WebSocketDisconnect

KEY = "opsn_test-key"


def _snapshot(**extra):
    return {
        "type": "snapshot",
        "collected_at": time.time(),
        "host": {"hostname": "node-a", "os": "Debian GNU/Linux 13", "arch": "arm64"},
        "docker": {"available": True, "version": "29.0.0"},
        "containers": [
            {
                "id": "abc123",
                "name": "jellyfin",
                "image": "jellyfin/jellyfin:10.11",
                "state": "running",
                "status": "Up 2 hours (healthy)",
                "ports": [{"ip": "0.0.0.0", "private": 8096, "public": 8096, "type": "tcp"}],
                "labels": {
                    "com.docker.compose.project": "media",
                    "SECRET_LOOKING_LABEL": "should be dropped",
                },
            }
        ],
        **extra,
    }


def test_unknown_key_refused(agent_client):
    with pytest.raises(WebSocketDisconnect):
        with agent_client.websocket_connect(
            "/agent/v1/connect", headers={"Authorization": "Bearer wrong"}
        ) as ws:
            ws.receive_json()


def test_missing_key_refused(agent_client):
    with pytest.raises(WebSocketDisconnect):
        with agent_client.websocket_connect("/agent/v1/connect") as ws:
            ws.receive_json()


def test_snapshot_stored_and_shown(state, agent_client, admin):
    state.db.add_node("node-a", KEY)
    with agent_client.websocket_connect(
        "/agent/v1/connect", headers={"Authorization": f"Bearer {KEY}"}
    ) as ws:
        welcome = ws.receive_json()
        assert welcome["type"] == "welcome" and welcome["role"] == "primary" and welcome["term"] == 1
        ws.send_json({"type": "hello", "agent_version": "0.1.0", "address": "192.0.2.10"})
        ws.send_json({"type": "not-a-real-type"})  # ignored, connection stays up
        ws.send_json(_snapshot())
        ws.send_json({"type": "heartbeat"})

        nodes = admin.get("/api/v1/dashboard").json()["nodes"]
        assert len(nodes) == 1
        node = nodes[0]
        assert node["online"] is True
        assert node["agent_version"] == "0.1.0"
        assert node["host"]["arch"] == "arm64"
        c = node["containers"][0]
        assert c["key"] == "container:node-a/jellyfin"
        assert c["service"]["id"] == "jellyfin"
        assert c["url"] == "http://192.0.2.10:8096"
        assert c["labels"] == {"com.docker.compose.project": "media"}

    # After the agent goes away the cached data stays, and the node is
    # still considered online until it has been quiet for a while.
    node = admin.get("/api/v1/dashboard").json()["nodes"][0]
    assert node["containers"][0]["name"] == "jellyfin"
    assert state.is_online("node-a", time.time() - 10)
    assert not state.is_online("node-a", time.time() - 600)


def test_reconnect_replaces_old_connection(state, agent_client):
    state.db.add_node("node-a", KEY)
    headers = {"Authorization": f"Bearer {KEY}"}
    with agent_client.websocket_connect("/agent/v1/connect", headers=headers) as first:
        first.receive_json()
        with agent_client.websocket_connect("/agent/v1/connect", headers=headers) as second:
            second.receive_json()
            assert state.connections["node-a"] is not None
            with pytest.raises(WebSocketDisconnect):
                first.receive_json()
