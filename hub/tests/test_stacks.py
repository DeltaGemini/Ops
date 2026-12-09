# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compose stacks update as a group: pull all, redeploy in order, check
together, roll back together."""

from __future__ import annotations

import asyncio
import base64
import json
import time

from ops_hub import jobs, policies
from ops_hub.stacks import depends_on, set_together, start_order, together

KEY = "opsn_test-key"


def _labels(service, depends=""):
    labels = {"com.docker.compose.project": "photos", "com.docker.compose.service": service}
    if depends:
        labels["com.docker.compose.depends_on"] = depends
    return labels


CONTAINERS = [
    {"id": "1", "name": "photos-server", "image": "example/server:release",
     "labels": _labels("server", "redis:service_started:false,ml:service_started:false")},
    {"id": "2", "name": "photos-ml", "image": "example/ml:release", "labels": _labels("ml")},
    {"id": "3", "name": "other", "image": "example/other:1", "labels": {}},
]
KEYS = ["container:node-a/photos-server", "container:node-a/photos-ml"]


def _node(state, unhealthy=()):
    state.db.add_node("node-a", KEY)
    state.db.set_agent_info("node-a", {"agent_version": "test", "executor": True})
    containers = [dict(c, state="running", status="Up (unhealthy)" if c["name"] in unhealthy else "Up 1 minute")
                  for c in CONTAINERS]
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": containers})


class Agent:
    """Answers like an executor; `answers` overrides by (command, container)."""

    def __init__(self, state, answers=None):
        self.state, self.answers, self.sent = state, answers or {}, []

    async def send_json(self, msg):
        p = json.loads(base64.b64decode(msg["envelope"]["payload"]))
        cmd, name = p["command"], p["container"]
        self.sent.append((cmd, name))
        answer = {"status": "done", "image_before": "sha256:old", "image_after": "sha256:new"}
        answer = {**answer, **self.answers.get((cmd, name), {}), "id": p["id"], "command": cmd}
        asyncio.get_running_loop().call_soon(self.state.commands.resolve, msg["request"], answer)


async def _run(state, keys=KEYS, skipped=None):
    job = state.jobs.start("update", keys, skipped=skipped)
    await asyncio.gather(*state.jobs.tasks)
    return state.db.get_job(job["id"])


def _fast(monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs, "HEALTH_WAIT", 0.05)


def test_start_order_and_depends_label():
    assert depends_on({"labels": _labels("x", "db:service_healthy:false, redis:service_started:true")}) == {"db", "redis"}
    a, b, c = object(), object(), object()
    members = [(a, {"labels": _labels("server", "ml:service_started:false")}),
               (b, {"labels": _labels("ml", "db:x:y")}), (c, {"labels": _labels("db")})]
    assert start_order(members) == [c, b, a]
    # A cycle keeps the given order rather than looping.
    loop = [(a, {"labels": _labels("p", "q:x:y")}), (b, {"labels": _labels("q", "p:x:y")})]
    assert start_order(loop) == [a, b]


def test_stack_pulls_everything_first_then_redeploys_in_order(state, monkeypatch):
    _fast(monkeypatch)
    _node(state)
    agent = Agent(state)
    state.connections["node-a"] = agent
    job = asyncio.run(_run(state))
    assert job["status"] == "done"
    assert agent.sent == [("pull_image", "photos-server"), ("pull_image", "photos-ml"),
                          ("redeploy_stack", "photos-ml"), ("redeploy_stack", "photos-server")]
    for item in job["items"]:
        assert item["status"] == "done" and item["group"] == "photos"
        assert [s["command"] for s in item["steps"]] == ["pull_image", "redeploy_stack", "health"]


def test_a_failed_pull_leaves_the_whole_stack_alone(state, monkeypatch):
    _fast(monkeypatch)
    _node(state)
    agent = Agent(state, {("pull_image", "photos-ml"): {"status": "failed", "error": "registry unreachable"}})
    state.connections["node-a"] = agent
    job = asyncio.run(_run(state))
    assert not any(cmd == "redeploy_stack" for cmd, _ in agent.sent)
    server, ml = job["items"]
    assert ml["status"] == "failed"
    assert server["status"] == "skipped" and "photos-ml couldn't be pulled" in server["note"]


def test_an_unhealthy_member_rolls_back_the_stack(state, monkeypatch):
    _fast(monkeypatch)
    _node(state, unhealthy=("photos-server",))
    agent = Agent(state)
    state.connections["node-a"] = agent
    job = asyncio.run(_run(state))
    server, ml = job["items"]
    assert server["status"] == "unhealthy" and "put back" in server["note"]
    assert ml["status"] == "rolled_back" and "because photos-server failed" in ml["note"]
    assert sorted(n for cmd, n in agent.sent if cmd == "rollback") == ["photos-ml", "photos-server"]
    assert job["status"] == "partial"


def test_unchanged_members_are_not_rolled_back(state, monkeypatch):
    _fast(monkeypatch)
    _node(state, unhealthy=("photos-server",))
    agent = Agent(state, {("pull_image", "photos-ml"): {"image_before": "sha256:same", "image_after": "sha256:same"}})
    state.connections["node-a"] = agent
    asyncio.run(_run(state))
    assert [n for cmd, n in agent.sent if cmd == "rollback"] == ["photos-server"]


def test_one_at_a_time_when_the_owner_says_so(state, monkeypatch):
    _fast(monkeypatch)
    _node(state)
    set_together(state.db, "node-a", "photos", False)
    assert not together(state.db, "node-a", "photos") and together(state.db, "node-a", "other")
    agent = Agent(state)
    state.connections["node-a"] = agent
    asyncio.run(_run(state))
    assert agent.sent == [("pull_image", "photos-server"), ("redeploy_stack", "photos-server"),
                          ("pull_image", "photos-ml"), ("redeploy_stack", "photos-ml")]
    set_together(state.db, "node-a", "photos", True)
    assert state.db.get_setting("stack_modes") == {}


def test_a_skipped_member_skips_its_stack(state, monkeypatch):
    _fast(monkeypatch)
    _node(state)
    agent = Agent(state)
    state.connections["node-a"] = agent
    job = asyncio.run(_run(state, skipped={KEYS[1]: "Skipped: no rollback copy."}))
    assert agent.sent == []
    assert job["items"][0]["status"] == "skipped" and "photos-ml" in job["items"][0]["note"]


def test_automatic_updates_wait_for_the_whole_stack(state, monkeypatch):
    _node(state)
    upd = {"status": "update"}

    def fake_nodes(_state, with_widgets=True):
        cs = [dict(c, key=f"container:node-a/{c['name']}", update=upd if c["name"] != "other" else None)
              for c in CONTAINERS]
        return [{"name": "node-a", "containers": cs}]

    monkeypatch.setattr(policies, "build_nodes", fake_nodes)
    found = [(KEYS[0], "update:x")]
    # The machine-learning container also has an update but is manual: wait.
    assert policies._whole_stacks(state, found) == []
    assert policies._whole_stacks(state, found + [(KEYS[1], "update:y")]) == found + [(KEYS[1], "update:y")]
    set_together(state.db, "node-a", "photos", False)
    assert policies._whole_stacks(state, found) == found


def test_stack_mode_api(state, admin):
    _node(state)
    r = admin.put("/api/v1/updates/stack", json={"node": "node-a", "project": "photos", "together": False})
    assert r.status_code == 200
    assert state.db.get_setting("stack_modes") == {"node-a/photos": "separate"}
    assert admin.put("/api/v1/updates/stack", json={"node": "node-a", "project": "nope", "together": True}).status_code == 404


def test_containers_sharing_the_network_are_checked_with_it(state, monkeypatch):
    """A VPN container's clients are recreated by the executor and count as
    part of its update: if one doesn't come back, the update failed."""
    _fast(monkeypatch)
    _node(state)
    follower = {"followers": ["other"], "note": "Also recreated other, which shares photos-ml's network."}
    agent = Agent(state, {("redeploy_stack", "photos-ml"): follower})
    state.connections["node-a"] = agent
    job = asyncio.run(_run(state, keys=["container:node-a/photos-ml"]))
    (ml,) = job["items"]
    redeploy = next(s for s in ml["steps"] if s["command"] == "redeploy_stack")
    assert redeploy["followers"] == ["other"] and "Also recreated other" in redeploy["note"]
    assert ml["status"] == "done"

    # The same, with the client not running afterwards: the update failed.
    snap = state.db.list_nodes()[0].snapshot
    for c in snap["containers"]:
        if c["name"] == "other":
            c["state"], c["status"] = "exited", "Exited (128) 1 second ago"
    state.db.set_snapshot("node-a", snap)
    agent.sent.clear()
    job = asyncio.run(_run(state, keys=["container:node-a/photos-ml"]))
    (ml,) = job["items"]
    health = next(s for s in ml["steps"] if s["command"] == "health")
    assert ml["status"] == "unhealthy" and "other is exited" in health["error"]
