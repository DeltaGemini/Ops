# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live tiles: quick readings relayed to open dashboards, never stored."""

from __future__ import annotations

import asyncio
import json

import pytest

from ops_hub.config import _live_interval

KEY = "opsn_live-test"


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


def test_live_readings_reach_open_streams_only(state):
    live = state.live
    ws = FakeWS()
    state.connections["node-a"] = ws

    async def go():
        async def connected():
            return False

        gen = live.stream(connected)
        runner = asyncio.create_task(live.run())
        first = asyncio.create_task(gen.__anext__())
        await asyncio.sleep(0.05)
        assert ws.sent and ws.sent[-1] == {"type": "live", "every": 2.0, "for": 30.0}
        live.publish("node-a", {"cpu": 42.0, "temps": []})
        line = await asyncio.wait_for(first, 1)
        runner.cancel()
        await gen.aclose()
        return line

    line = asyncio.run(go())
    assert line.startswith("event: live\n")
    body = json.loads(line.split("data: ", 1)[1])
    assert body["node"] == "node-a" and body["metrics"]["cpu"] == 42.0
    assert not live.queues
    assert state.db.get_node("node-a") is None  # nothing stored


def test_agent_live_message_is_relayed_not_stored(state, agent_client):
    state.db.add_node("node-a", KEY)
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.receive_json()
        ws.send_json({"type": "live_metrics", "cpu": 77.0, "temps": [], "fans": [], "disks": []})
        ws.send_json({"type": "heartbeat"})
    assert state.live.latest.get("node-a") is None  # forgotten on disconnect
    assert (state.db.get_node("node-a").metrics or {}).get("cpu") is None


def test_live_endpoint_needs_login_and_can_be_off(web, admin, make_state):
    web.cookies.clear()
    assert web.get("/api/v1/live").status_code in (401, 403)
    assert _live_interval("0") == 0 and _live_interval("5") == 5
    with pytest.raises(ValueError):
        _live_interval("0.5")
