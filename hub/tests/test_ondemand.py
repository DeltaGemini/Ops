# SPDX-License-Identifier: AGPL-3.0-or-later
"""The image cleanup report and container log tails, read from agents on request."""

from __future__ import annotations

import asyncio
import logging
import time

from ops_hub.ondemand import classify

KEY_A = "opsn_test-key-a"
KEY_B = "opsn_test-key-b"
OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64
SPARE = "sha256:" + "3" * 64
DANGLING = "sha256:" + "4" * 64
KEPT = "sha256:" + "5" * 64
STOPPED = "sha256:" + "6" * 64

SECRET_LINE = "db password is CHANGE_ME"


class FakeAgent:
    """Stands in for an agent's websocket: answers image and log requests."""

    def __init__(self, state, node="node-a", images=None, logs=None):
        self.state, self.node = state, node
        self.images = images if images is not None else {"read_at": time.time(), "images": IMAGES}
        self.logs = logs if logs is not None else {"lines": [
            {"stream": "stdout", "time": "2026-12-18T10:00:00Z", "text": "ready"},
            {"stream": "stderr", "time": "2026-12-18T10:00:01Z", "text": SECRET_LINE},
        ]}
        self.sent: list[dict] = []

    async def send_json(self, msg):
        self.sent.append(msg)
        answer = self.images if msg["type"] == "images" else self.logs
        asyncio.get_running_loop().call_soon(self.state.reads.resolve, self.node, msg["request"], answer)


IMAGES = [
    {"id": NEW, "tags": ["example/app:1.3"], "created": 1, "size": 500, "shared_size": 100},
    {"id": OLD, "tags": ["example/app:1.2"], "created": 1, "size": 400, "shared_size": 100},
    {"id": DANGLING, "tags": [], "created": 1, "size": 50, "shared_size": 0},
    {"id": KEPT, "tags": ["ops-rollback/app:previous"], "created": 1, "size": 450, "shared_size": 100},
    {"id": STOPPED, "tags": ["example/tool:2"], "created": 1, "size": 30, "shared_size": 0},
]


def _node(state, name="node-a", key=KEY_A, logs=True, images=True):
    state.db.add_node(name, key)
    state.db.set_agent_info(name, {"agent_version": "test", "images": images, "logs": logs})
    state.db.set_snapshot(name, {
        "collected_at": time.time(),
        "containers": [
            {"id": "1", "name": "app", "image": "example/app:1.3", "image_id": NEW, "labels": {},
             "state": "running", "status": "Up 1 minute"},
            {"id": "2", "name": "tool", "image": "example/tool:2", "image_id": STOPPED, "labels": {},
             "state": "exited", "status": "Exited (0) 1 day ago"},
        ],
    })


def test_classify_splits_unused_dangling_and_rollback_copies():
    containers = [{"image_id": NEW}, {"image_id": STOPPED}]
    r = classify(IMAGES, containers)
    assert r["in_use"] == 2  # a stopped container still uses its image
    assert [(e["id"], e["kind"]) for e in r["unused"]] == [("111111111111", "unused"), ("444444444444", "dangling")]
    assert r["unused"][0]["unique_size"] == 300 and r["dangling"] == 1
    assert r["rollback"] == [{"id": "555555555555", "tags": ["ops-rollback/app:previous"], "created": 1,
                              "size": 450, "unique_size": 350, "shared_known": True, "container": "app"}]
    assert r["reclaim_min"] == 350 and r["reclaim_max"] == 450 and r["sizes_exact"]


def test_classify_without_shared_sizes_is_not_exact():
    r = classify([{"id": OLD, "tags": ["x:1"], "size": 400, "shared_size": -1}], [])
    assert r["unused"][0]["unique_size"] == 400 and not r["sizes_exact"]


def test_image_report_refreshes_connected_nodes_only(state, admin):
    _node(state)
    _node(state, "node-b", KEY_B)
    _node(state, "node-c", "opsn_test-key-c", images=False)  # an older agent
    agent = FakeAgent(state)
    state.connections["node-a"] = agent
    state.connections["node-c"] = FakeAgent(state, "node-c")

    assert admin.get("/api/v1/images").json()["refreshed_at"] is None
    r = admin.post("/api/v1/images/refresh")
    assert r.status_code == 200, r.text
    nodes = {n["node"]: n for n in r.json()["nodes"]}
    a = nodes["node-a"]
    assert a["supported"] and a["connected"] and a["total"] == 5 and a["in_use"] == 2
    assert [e["id"] for e in a["unused"]] == ["111111111111", "444444444444"]
    assert a["rollback"][0]["container"] == "app"
    assert nodes["node-b"]["read_at"] is None and not nodes["node-b"]["connected"]
    assert not nodes["node-c"]["supported"] and nodes["node-c"]["read_at"] is None
    assert [m["type"] for m in agent.sent] == ["images"]
    assert state.connections["node-c"].sent == []

    # A second refresh straight away reuses the lists just read.
    admin.post("/api/v1/images/refresh")
    assert len(agent.sent) == 1

    # Gone offline: the last list stays, with when it was read.
    del state.connections["node-a"]
    a = {n["node"]: n for n in admin.get("/api/v1/images").json()["nodes"]}["node-a"]
    assert a["read_at"] and a["unused"] and not a["connected"]


def test_image_report_explains_a_proxy_refusal(state, admin):
    _node(state)
    state.connections["node-a"] = FakeAgent(state, images={
        "read_at": time.time(), "images": [],
        "error": "the socket proxy doesn't allow reading images; set IMAGES=1 on it (GET only)"})
    a = admin.post("/api/v1/images/refresh").json()["nodes"][0]
    assert "IMAGES=1" in a["error"] and "unused" not in a


def test_answers_from_another_node_are_ignored(state):
    async def go():
        fut = asyncio.get_running_loop().create_future()
        state.reads.pending["r1"] = ("node-a", fut)
        state.reads.resolve("node-b", "r1", {"images": []})
        assert not fut.done()
        state.reads.resolve("node-a", "r1", {"images": []})
        assert fut.done()

    asyncio.run(go())


def test_agent_messages_are_accepted(state, agent_client, monkeypatch):
    _node(state)
    got = []
    monkeypatch.setattr(state.reads, "resolve", lambda node, request, result: got.append((node, request, result)))
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {KEY_A}"}) as ws:
        ws.receive_json()  # welcome
        ws.send_json({"type": "hello", "agent_version": "test", "images": True, "logs": False})
        ws.send_json({"type": "images_result", "request": "r1",
                      "result": {"read_at": 1.0, "images": [{"id": OLD, "tags": ["x:1"], "size": 5}]}})
        ws.send_json({"type": "logs_result", "request": "r2",
                      "result": {"lines": [{"stream": "stdout", "text": "hi"}], "truncated": True}})
        deadline = time.time() + 5
        while len(got) < 2:
            assert time.time() < deadline
            time.sleep(0.02)
    assert got[0][0] == "node-a" and got[0][1] == "r1" and got[0][2].images[0].id == OLD
    assert got[1][1] == "r2" and got[1][2].lines[0].text == "hi" and got[1][2].truncated
    info = state.db.get_node("node-a").agent_info
    assert info["images"] is True and info["logs"] is False


def test_log_tail_is_passed_on_and_never_stored(state, admin, caplog):
    _node(state)
    agent = FakeAgent(state)
    state.connections["node-a"] = agent
    with caplog.at_level(logging.DEBUG):
        r = admin.get("/api/v1/nodes/node-a/containers/app/logs?lines=50")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [line["text"] for line in body["lines"]] == ["ready", SECRET_LINE]
    assert body["lines"][1]["stream"] == "stderr"
    assert r.headers["cache-control"] == "no-store"
    assert agent.sent == [{"type": "logs", "request": agent.sent[0]["request"], "container": "app", "lines": 50}]
    # Who read it is logged; what it said is not, and nothing is kept.
    assert "read the last 50 log lines of app on node-a" in caplog.text
    assert SECRET_LINE not in caplog.text
    for f in state.settings.data_dir.rglob("*"):
        if f.is_file():
            assert SECRET_LINE.encode() not in f.read_bytes(), f


def test_log_tail_refusals(state, admin):
    _node(state)
    _node(state, "node-b", KEY_B, logs=False)
    _node(state, "node-c", "opsn_test-key-c", logs=False, images=False)
    assert admin.get("/api/v1/nodes/node-a/containers/nope/logs").status_code == 404
    assert admin.get("/api/v1/nodes/nope/containers/app/logs").status_code == 404
    r = admin.get("/api/v1/nodes/node-a/containers/app/logs")
    assert r.status_code == 409 and "connected" in r.json()["detail"]
    r = admin.get("/api/v1/nodes/node-b/containers/app/logs")
    assert r.status_code == 409 and "OPS_CONTAINER_LOGS=on" in r.json()["detail"]
    r = admin.get("/api/v1/nodes/node-c/containers/app/logs")
    assert r.status_code == 409 and "too old" in r.json()["detail"]
    assert admin.get("/api/v1/nodes/node-a/containers/app/logs?lines=5000").status_code == 422
    state.connections["node-a"] = FakeAgent(state, logs={"lines": [], "error": "the socket proxy doesn't allow it"})
    r = admin.get("/api/v1/nodes/node-a/containers/app/logs")
    assert r.status_code == 409 and "socket proxy" in r.json()["detail"]


def test_dashboard_says_which_nodes_offer_logs(state, admin):
    _node(state)
    _node(state, "node-b", KEY_B, logs=False)
    nodes = {n["name"]: n for n in admin.get("/api/v1/dashboard").json()["nodes"]}
    assert nodes["node-a"]["logs"] is True and nodes["node-b"]["logs"] is False


def test_image_and_log_routes_need_a_login(web):
    assert web.get("/api/v1/images").status_code == 401
    assert web.post("/api/v1/images/refresh").status_code == 401
    assert web.get("/api/v1/nodes/node-a/containers/app/logs").status_code == 401
