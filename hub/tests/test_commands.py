# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signed commands to executors and the update jobs built from them."""

from __future__ import annotations

import asyncio
import base64
import json
import time

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ops_hub import commands, jobs
from ops_hub.cli import main as cli_main
from ops_hub.commands import CommandError, split_key

from .conftest import steady_loop

KEY = "opsn_test-key"
CONTAINER = "container:node-a/app"


class FakeAgent:
    """Stands in for an agent's websocket: answers each exec like an executor."""

    def __init__(self, state, answers=None):
        self.state = state
        self.answers = answers or {}
        self.sent: list[dict] = []

    async def send_json(self, msg):
        self.sent.append(msg)
        payload = json.loads(base64.b64decode(msg["envelope"]["payload"]))
        cmd = payload["command"]
        if cmd == "preview":
            answer = {"status": "done", "preview": f"omv-compose-run stack {payload['action']} app",
                      "stack": "stack", "service": "app"}
        elif cmd == "pull_image":
            answer = {"status": "done", "image_before": "sha256:old", "image_after": "sha256:new"}
        else:
            answer = {"status": "done", "image_before": "sha256:new", "image_after": "sha256:new"}
        answer = {**answer, **self.answers.get(cmd, {}), "id": payload["id"], "command": cmd}
        asyncio.get_running_loop().call_soon(self.state.commands.resolve, msg["request"], answer)


def _node(state, executor=True, running=True):
    state.db.add_node("node-a", KEY)
    state.db.set_agent_info("node-a", {"agent_version": "test", "executor": executor})
    state.db.set_snapshot("node-a", {
        "collected_at": time.time(),
        "containers": [{"id": "1", "name": "app", "image": "example/app:1.2", "labels": {},
                        "state": "running" if running else "exited", "status": "Up 1 minute"}],
    })


def _payload(env):
    return json.loads(base64.b64decode(env["payload"]))


def test_split_key():
    assert split_key("container:node-a/app") == ("node-a", "app")
    assert split_key("link:x") is None
    assert split_key("container:node-a/") is None


def test_envelope_is_signed_and_verifiable(state):
    state.db.set_meta("term", "3")
    request, env = state.commands.envelope("node-a", "preview", "app", "pull")
    raw = base64.b64decode(env["payload"])
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(commands.public_key_b64(state.commands.signer)))
    pub.verify(base64.b64decode(env["sig"]), raw)
    with pytest.raises(InvalidSignature):
        pub.verify(base64.b64decode(env["sig"]), raw + b" ")
    p = json.loads(raw)
    assert p["id"] == request and p["v"] == 1 and p["hub"] == env["hub"] == state.settings.hub_name
    assert p["node"] == "node-a" and p["command"] == "preview" and p["action"] == "pull"
    assert p["term"] == state.db.term and len(p["nonce"]) >= 16
    assert abs(p["issued_at"] - time.time()) < 5
    # A fresh id and nonce every time.
    _, env2 = state.commands.envelope("node-a", "preview", "app", "pull")
    assert _payload(env2)["nonce"] != p["nonce"] and _payload(env2)["id"] != p["id"]


def test_signing_key_is_kept_across_restarts(make_state):
    a = make_state()
    first = commands.public_key_b64(a.commands.signer)
    a.db.close()
    assert commands.public_key_b64(make_state().commands.signer) == first


def test_signing_key_cli(state, capsys, monkeypatch):
    monkeypatch.setenv("OPS_DATA_DIR", str(state.settings.data_dir))
    monkeypatch.setenv("OPS_ADMIN_PASSWORD_FILE", str(state.settings.admin_password_file))
    monkeypatch.setenv("OPS_HUB_NAME", "hub-a")
    assert cli_main(["signing-key"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"hub-a": commands.public_key_b64(state.commands.signer)}


def test_why_commands_cannot_be_sent(state, make_state):
    assert "offline" in state.commands.can_send("node-a")
    _node(state, executor=False)
    # Seen recently (for example by the other hub) but not connected here.
    state.db.touch_node("node-a")
    assert "isn't connected to this hub" in state.commands.can_send("node-a")
    state.connections["node-a"] = FakeAgent(state)
    assert "No executor" in state.commands.can_send("node-a")
    state.db.set_agent_info("node-a", {"executor": True})
    assert state.commands.can_send("node-a") is None


def test_standby_never_sends(make_state, tmp_path):
    standby = make_state(role="standby")
    assert "standby" in standby.commands.can_send("node-a")


def test_send_raises_when_blocked(state):
    with pytest.raises(CommandError, match="offline"):
        asyncio.run(state.commands.send("node-a", "preview", "app", "pull"))


def test_send_times_out(state):
    _node(state)

    class Silent:
        async def send_json(self, msg):
            pass

    state.connections["node-a"] = Silent()
    with pytest.raises(CommandError, match="in time"):
        asyncio.run(state.commands.send("node-a", "preview", "app", "pull", timeout=0.05))
    assert state.commands.pending == {}


def test_preview(state):
    _node(state)
    state.connections["node-a"] = FakeAgent(state)
    [item] = asyncio.run(state.jobs.preview([CONTAINER]))
    assert item["ok"] and item["stack"] == "stack" and item["service"] == "app"
    assert item["pull"].endswith("pull app") and item["up"].endswith("up app")


def test_preview_names_containers_sharing_the_network(state):
    _node(state)
    state.connections["node-a"] = FakeAgent(state, {"preview": {"followers": ["torrent"]}})
    [item] = asyncio.run(state.jobs.preview([CONTAINER]))
    assert item["ok"] and item["followers"] == ["torrent"]


def test_preview_reports_refusals(state):
    _node(state)
    state.connections["node-a"] = FakeAgent(state, {"preview": {"status": "refused", "error": "not managed by OMV"}})
    [item] = asyncio.run(state.jobs.preview([CONTAINER]))
    assert not item["ok"] and "not managed" in item["error"]


async def _wait(state, job):
    await asyncio.gather(*state.jobs.tasks)
    return state.db.get_job(job["id"])


def test_update_job(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    agent = FakeAgent(state)
    state.connections["node-a"] = agent

    async def go():
        job = state.jobs.start("update", [CONTAINER])
        assert job["status"] == "running"
        return await _wait(state, job)

    job = asyncio.run(go())
    assert job["status"] == "done" and job["finished_at"]
    [item] = job["items"]
    assert item["status"] == "done"
    assert [s["command"] for s in item["steps"]] == ["pull_image", "redeploy_stack", "health"]
    assert [_payload(m["envelope"])["command"] for m in agent.sent] == ["pull_image", "redeploy_stack"]
    assert state.db.list_jobs()[0]["id"] == job["id"]


def test_update_with_nothing_new_is_unchanged(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    state.connections["node-a"] = FakeAgent(state, {"pull_image": {"image_before": "sha256:a", "image_after": "sha256:a"},
                                                     "redeploy_stack": {"image_before": "sha256:a",
                                                                        "image_after": "sha256:a"}})
    job = asyncio.run(_start_and_wait(state, "update"))
    assert job["items"][0]["status"] == "unchanged" and job["status"] == "done"


async def _start_and_wait(state, kind):
    return await _wait(state, state.jobs.start(kind, [CONTAINER]))


def test_failed_pull_stops_and_alerts(state, monkeypatch):
    _node(state)
    agent = FakeAgent(state, {"pull_image": {"status": "failed", "error": "registry unreachable"}})
    state.connections["node-a"] = agent
    alerts = []

    class Notifier:
        configured = True

        async def send(self, title, message, **kw):
            alerts.append((title, message))

    monkeypatch.setattr(state, "notifier", Notifier())
    job = asyncio.run(_start_and_wait(state, "update"))
    assert job["status"] == "failed"
    item = job["items"][0]
    assert item["status"] == "failed" and len(item["steps"]) == 1
    assert item["steps"][0]["error"] == "registry unreachable"
    assert len(agent.sent) == 1  # no redeploy after a failed pull
    assert alerts and "app on node-a" in alerts[0][1]


def test_unhealthy_after_update(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs, "HEALTH_WAIT", 0.05)
    _node(state, running=False)
    state.connections["node-a"] = FakeAgent(state)
    job = asyncio.run(_start_and_wait(state, "update"))
    item = job["items"][0]
    assert item["status"] == "unhealthy" and job["status"] == "partial"
    health, back = item["steps"][-2:]
    assert "exited" in health["error"]
    assert back["command"] == "rollback" and "put back" in item["note"]


def test_a_one_shot_helper_is_healthy_when_it_finishes_again(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs, "HEALTH_WAIT", 0.05)
    _node(state, running=False)
    snap = state.db.get_node("node-a").snapshot
    snap["containers"][0]["status"] = "Exited (0) 2 hours ago"
    state.db.set_snapshot("node-a", snap)
    state.connections["node-a"] = FakeAgent(state)
    job = asyncio.run(_start_and_wait(state, "update"))
    assert job["items"][0]["status"] in ("done", "unchanged") and job["status"] != "partial"
    # A container that had crashed (non-zero exit) is still unhealthy.
    assert not commands.is_one_shot({"state": "exited", "status": "Exited (1) 2 hours ago"})
    assert not commands.is_one_shot({"state": "running", "status": "Up"})


def test_rollback_job(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    agent = FakeAgent(state)
    state.connections["node-a"] = agent
    job = asyncio.run(_start_and_wait(state, "rollback"))
    assert job["status"] == "done"
    assert [_payload(m["envelope"])["command"] for m in agent.sent] == ["rollback"]


def test_restart_marks_running_jobs_interrupted(make_state):
    a = make_state()
    a.db.save_job({"id": "j1", "kind": "update", "created_at": time.time(), "finished_at": None,
                   "status": "running", "items": [{"key": CONTAINER, "status": "running", "steps": []}]})
    a.db.close()
    b = make_state()
    job = b.db.get_job("j1")
    assert job["status"] == "interrupted" and job["items"][0]["status"] == "interrupted"


def test_exec_result_from_agent_resolves(state, agent_client):
    _node(state)
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.receive_json()  # welcome
        ws.send_json({"type": "hello", "agent_version": "test", "node_name": "node-a", "executor": True})
        ws.send_json({"type": "heartbeat"})
        deadline = time.time() + 5
        while not (state.db.get_node("node-a").agent_info or {}).get("executor"):
            assert time.time() < deadline
            time.sleep(0.02)
        assert state.commands.can_send("node-a") is None


# --- API -------------------------------------------------------------------


def test_api_requires_login(web):
    assert web.post("/api/v1/updates/preview", json={"keys": [CONTAINER]}).status_code == 401
    assert web.get("/api/v1/updates/jobs").status_code == 401


def test_api_rejects_unknown_containers_and_unconfirmed(state, admin):
    _node(state)
    r = admin.post("/api/v1/updates/apply", json={"keys": ["container:node-a/nope"], "confirm": True})
    assert r.status_code == 404
    r = admin.post("/api/v1/updates/apply", json={"keys": [CONTAINER]})
    assert r.status_code == 422
    r = admin.post("/api/v1/updates/apply", json={"keys": [], "confirm": True})
    assert r.status_code == 422


def test_api_apply_refuses_offline_node(state, admin):
    _node(state)
    r = admin.post("/api/v1/updates/apply", json={"keys": [CONTAINER], "confirm": True})
    assert r.status_code == 409 and "connected" in r.json()["detail"]


def test_api_jobs(state, admin):
    state.db.save_job({"id": "abc", "kind": "update", "created_at": 1.0, "finished_at": 2.0,
                       "status": "done", "items": []})
    assert admin.get("/api/v1/updates/jobs").json()["jobs"][0]["id"] == "abc"
    assert admin.get("/api/v1/updates/jobs/abc").json()["status"] == "done"
    assert admin.get("/api/v1/updates/jobs/nope").status_code == 404


def test_api_preview_and_apply(state, admin, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    state.connections["node-a"] = FakeAgent(state)
    r = admin.post("/api/v1/updates/preview", json={"keys": [CONTAINER]})
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["ok"]
    with steady_loop(admin):
        r = admin.post("/api/v1/updates/apply", json={"keys": [CONTAINER, CONTAINER], "confirm": True})
        assert r.status_code == 202, r.text
        job = r.json()
        assert job["kind"] == "update" and len(job["items"]) == 1
        deadline = time.time() + 5
        while admin.get(f"/api/v1/updates/jobs/{job['id']}").json()["status"] == "running":
            assert time.time() < deadline
            time.sleep(0.02)
    assert admin.get(f"/api/v1/updates/jobs/{job['id']}").json()["status"] == "done"


def test_updates_list_says_why_blocked(state, admin):
    _node(state)
    items = admin.get("/api/v1/updates").json()["items"]
    for i in items:
        assert "connected" in (i["blocked"] or "")


def test_a_newer_tag_alone_is_not_offered_as_an_update():
    from ops_hub.routes.updates import tag_change
    c = {"image": "registry.example.internal/db:1.4.12"}
    why = tag_change(c, {"status": "newer", "tag": "1.4.12", "newer": ["1.8.10", "1.8.9"]})
    assert why and "change the tag 1.4.12 to 1.8.10 in your deploy backend" in why
    assert "17" in tag_change(c, {"status": "major", "tag": "1.4.12", "newer": [], "major": ["17"]})
    # A new image for the tag it uses is a real update, even with newer tags out.
    assert tag_change(c, {"status": "update", "tag": "1.4.12", "newer": ["1.8.10"]}) is None
    assert tag_change(c, {"status": "current", "tag": "1.4.12", "newer": []}) is None


def test_preview_and_steps_carry_the_no_rollback_note(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    note = "Rollback won't be possible: gone"
    state.connections["node-a"] = FakeAgent(state, {"preview": {"no_rollback": True, "note": note},
                                                     "pull_image": {"no_rollback": True, "note": note}})
    [item] = asyncio.run(state.jobs.preview([CONTAINER]))
    assert item["ok"] and item["no_rollback"] and item["note"] == note
    job = asyncio.run(_start_and_wait(state, "update"))
    pull = job["items"][0]["steps"][0]
    assert job["items"][0]["status"] == "done" and pull["no_rollback"] and pull["note"] == note


def _self_node(state, image="ghcr.io/example/ops-agent:latest", name="ops-agent", cid="2"):
    if state.db.get_node("node-a") is None:
        _node(state)
    snap = state.db.get_node("node-a").snapshot
    snap["containers"].append({"id": cid, "name": name, "image": image, "image_id": "sha256:old",
                               "labels": {}, "state": "running", "status": "Up"})
    state.db.set_snapshot("node-a", snap)


def _move_to(state, name, image_id):
    snap = state.db.get_node("node-a").snapshot
    for c in snap["containers"]:
        if c["name"] == name:
            c["image_id"] = image_id
    state.db.set_snapshot("node-a", snap)


def test_ops_updates_itself_on_request(state, admin, monkeypatch):
    from ops_hub.commands import SELF_REASON, is_self_image, policy_fixed

    assert is_self_image("ghcr.io/example/ops-agent:0.5")
    assert is_self_image("ghcr.io/example/ops-hub@sha256:" + "a" * 64)
    assert not is_self_image("example/app:1.2") and not is_self_image("sha256:" + "b" * 64)
    assert not is_self_image("example/ops-agent-helper:1")
    assert policy_fixed("ghcr.io/example/ops-agent:0.5") == SELF_REASON

    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _self_node(state)
    agent = FakeAgent(state, {"self_update": {"image_before": "sha256:old", "image_after": "sha256:new"}})
    state.connections["node-a"] = agent

    async def go():
        job = state.jobs.start("update", ["container:node-a/ops-agent", CONTAINER])
        await asyncio.sleep(0.05)
        _move_to(state, "ops-agent", "sha256:new")
        return await _wait(state, job)

    job = asyncio.run(go())
    cmds = [_payload(m["envelope"])["command"] for m in agent.sent]
    assert cmds == ["pull_image", "redeploy_stack", "self_update"]  # Ops's own agent goes last
    item = next(i for i in job["items"] if i["container"] == "ops-agent")
    assert item["status"] == "done" and [s["command"] for s in item["steps"]] == ["self_update", "health"]
    assert job["status"] == "done"
    r = admin.post("/api/v1/updates/rollback", json={"key": "container:node-a/ops-agent", "confirm": True})
    assert r.status_code == 409 and "executor" in r.json()["detail"]


async def _start_self(state):
    return await _wait(state, state.jobs.start("update", ["container:node-a/ops-agent"]))


def test_self_update_rolled_back_and_old_executor(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs, "SELF_WAIT", 0.1)
    _self_node(state)
    state.connections["node-a"] = FakeAgent(
        state, {"self_update": {"image_before": "sha256:old", "image_after": "sha256:new"}})
    job = asyncio.run(_start_self(state))
    [item] = job["items"]
    assert item["status"] == "unhealthy" and "previous one" in item["steps"][-1]["error"]

    state.connections["node-a"] = FakeAgent(
        state, {"self_update": {"status": "refused", "error": 'command "self_update" is not allowed'}})
    job = asyncio.run(_start_self(state))
    assert job["items"][0]["status"] == "refused" and "0.14" in job["items"][0]["steps"][0]["error"]


def test_self_update_unchanged_and_digest(state, admin):
    _self_node(state)
    state.connections["node-a"] = FakeAgent(state)  # answers image_before == image_after
    job = asyncio.run(_start_self(state))
    assert job["items"][0]["status"] == "unchanged"
    _self_node(state, image="ghcr.io/example/ops-hub@sha256:" + "a" * 64, name="ops-hub", cid="3")
    r = admin.post("/api/v1/updates/apply", json={"keys": ["container:node-a/ops-hub"], "confirm": True})
    assert r.status_code == 409 and "digest" in r.json()["detail"]


def test_this_hubs_own_update_finishes_after_restart(make_state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs.socket, "gethostname", lambda: "abcdef123456")
    a = make_state()
    _self_node(a, image="ghcr.io/example/ops-hub:latest", name="ops-hub", cid="abcdef1234567890")
    a.connections["node-a"] = FakeAgent(a, {"self_update": {"image_before": "sha256:old", "image_after": "sha256:new"}})

    async def cut_short():
        job = a.jobs.start("update", ["container:node-a/ops-hub"])
        await asyncio.sleep(0.05)
        for t in list(a.jobs.tasks):
            t.cancel()  # the executor replaced this process
        await asyncio.sleep(0)
        return job["id"]

    job_id = asyncio.run(cut_short())
    assert a.db.get_job(job_id)["items"][0]["self_restart"]
    a.db.close()

    b = make_state()
    assert b.db.get_job(job_id)["status"] == "running"  # kept for resume, not interrupted
    b.connections["node-a"] = FakeAgent(b)
    _move_to(b, "ops-hub", "sha256:new")
    asyncio.run(b.jobs.resume())
    job = b.db.get_job(job_id)
    assert job["status"] == "done" and job["items"][0]["status"] == "done"


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_container_control_job(state, monkeypatch, action):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state, running=action != "start")
    agent = FakeAgent(state)
    state.connections["node-a"] = agent

    async def go():
        job = state.jobs.start(action, [CONTAINER])
        if action == "stop":
            # The agent reports the container stopped a moment later.
            await asyncio.sleep(0.03)
            snap = state.db.get_node("node-a").snapshot
            snap["containers"][0]["state"] = "exited"
            state.db.set_snapshot("node-a", snap)
        elif action == "start":
            await asyncio.sleep(0.03)
            snap = state.db.get_node("node-a").snapshot
            snap["containers"][0]["state"] = "running"
            state.db.set_snapshot("node-a", snap)
        return await _wait(state, job)

    job = asyncio.run(go())
    assert job["status"] == "done", job
    assert [_payload(m["envelope"])["command"] for m in agent.sent] == [f"{action}_container"]
    steps = [s["command"] for s in job["items"][0]["steps"]]
    assert steps == [f"{action}_container", "stopped" if action == "stop" else "health"]


def test_container_control_refusal_is_reported(state, monkeypatch):
    _node(state)
    state.connections["node-a"] = FakeAgent(state, {"restart_container": {
        "status": "refused", "error": "starting and stopping containers is turned off on this node"}})
    job = asyncio.run(_start_and_wait(state, "restart"))
    assert job["status"] == "failed" and job["items"][0]["status"] == "refused"
    assert "turned off" in job["items"][0]["steps"][0]["error"]


def test_api_container_control(state, admin, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _node(state)
    body = {"key": CONTAINER, "action": "restart"}
    assert admin.post("/api/v1/containers/control", json=body).status_code == 422  # not confirmed
    assert admin.post("/api/v1/containers/control", json={**body, "action": "remove", "confirm": True}).status_code == 422
    r = admin.post("/api/v1/containers/control", json={**body, "confirm": True})
    assert r.status_code == 409 and "connected" in r.json()["detail"]
    state.connections["node-a"] = FakeAgent(state)
    r = admin.post("/api/v1/containers/control", json={**body, "confirm": True})
    assert r.status_code == 202, r.text
    assert r.json()["kind"] == "restart"
    r = admin.post("/api/v1/containers/control", json={"key": "container:node-a/nope", "action": "stop", "confirm": True})
    assert r.status_code == 404


def test_container_control_spares_ops_itself():
    from ops_hub.commands import control_why_not

    assert control_why_not("ghcr.io/example/ops-hub:0.10", "restart")
    assert control_why_not("ghcr.io/example/ops-agent:0.10", "stop")
    assert control_why_not("ghcr.io/example/ops-agent:0.10", "restart") is None
    assert control_why_not("example/app:1", "stop") is None


def test_unmanaged_containers_are_not_offered(state, admin):
    _node(state)
    agent = FakeAgent(state, {"preview": {"status": "refused", "unmanaged": True,
                                          "error": "app is not managed by the deploy backend"}})
    state.connections["node-a"] = agent
    [item] = asyncio.run(state.jobs.preview([CONTAINER]))
    assert not item["ok"]
    assert "not managed" in state.commands.why_not("node-a", {"key": CONTAINER, "id": "1", "image": "example/app:1.2"})
    # Recreated (a new ID): asked again.
    assert state.commands.why_not("node-a", {"key": CONTAINER, "id": "9", "image": "example/app:1.2"}) is None
    # A refusal about the command itself (an old term, say) isn't remembered.
    state.db.set_setting(commands.UNMANAGED_SETTING, {})
    state.commands.remember_unmanaged("node-a", "app", {"status": "refused", "error": "term 1 is older"})
    assert state.db.get_setting(commands.UNMANAGED_SETTING) == {}
    # Executors before 0.14 say it only in words.
    state.commands.remember_unmanaged("node-a", "app", {"status": "refused",
                                                         "error": "app is not managed by OpenMediaVault (x)"})
    assert CONTAINER in state.db.get_setting(commands.UNMANAGED_SETTING)
    state.commands.forget_unmanaged()
    assert state.db.get_setting(commands.UNMANAGED_SETTING) == {}
    assert commands.DIGEST_REASON == state.commands.why_not(
        "node-a", {"key": CONTAINER, "id": "2", "image": "example/app@sha256:" + "a" * 64})


def test_cannot_update_is_listed_apart_and_not_counted(state, admin):
    from ops_hub.registry import parse_ref
    from ops_hub.updates import SETTING, image_key

    _node(state)
    snap = state.db.get_node("node-a").snapshot
    pinned = "example/db:9@sha256:" + "a" * 64
    snap["containers"].append({"id": "5", "name": "db", "image": pinned, "image_id": "sha256:" + "c" * 64,
                               "labels": {}, "state": "running", "status": "Up"})
    state.db.set_snapshot("node-a", snap)
    new = "sha256:" + "b" * 64
    state.db.set_setting(SETTING, {"images": {image_key(parse_ref(pinned), "amd64"): {
        "ids": {"index": new}, "digest": new, "checked_at": 1, "error": None}}})
    items = {i["key"]: i for i in admin.get("/api/v1/updates").json()["items"]}
    db = items["container:node-a/db"]
    assert db["status"] == "update" and db["cannot_update"] and db["pin"] == "example/db:9@" + new
    assert admin.get("/api/v1/updates").json()["summary"]["waiting"] == 0
    # The dashboard says the same per container, so the Updates widget and
    # the companion app count it the same way as the header badge.
    dash = admin.get("/api/v1/dashboard").json()
    c = next(c for n in dash["nodes"] for c in n["containers"] if c["key"] == "container:node-a/db")
    assert c["update"]["status"] == "update" and c["update"]["waiting"] is False
    assert dash["updates"]["waiting"] == 0


def test_stop_on_failure_skips_the_rest(state):
    _node(state)
    snap = state.db.get_node("node-a").snapshot
    snap["containers"].append({**snap["containers"][0], "id": "2", "name": "web", "image": "example/web:1"})
    state.db.set_snapshot("node-a", snap)
    state.connections["node-a"] = FakeAgent(state, {"pull_image": {"status": "failed", "error": "registry unreachable"}})
    keys = [CONTAINER, "container:node-a/web"]

    async def run(**kw):
        return await _wait(state, state.jobs.start("update", keys, **kw))

    job = asyncio.run(run(stop_on_failure=True))
    first, second = job["items"]
    assert job["stop_on_failure"] is True and job["status"] == "failed"
    assert first["status"] == "failed"
    assert second["status"] == "skipped" and "app on node-a failed first" in second["note"]

    # Without the option, every container is tried.
    job = asyncio.run(run())
    assert [i["status"] for i in job["items"]] == ["failed", "failed"]


def test_update_check_older_than_the_image_learns_from_the_pull(state):
    """A release published after the last update check: the container runs
    the new image but the results only know the old one. Updating it pulls
    nothing new, and from then on it no longer counts as waiting."""
    from ops_hub.registry import parse_ref
    from ops_hub.updates import SETTING, container_update, image_key, record_pulled

    image = "ghcr.io/example/ops-agent:latest"
    _self_node(state, image=image)
    _move_to(state, "ops-agent", "sha256:new")
    key = image_key(parse_ref(image), "amd64")
    state.db.set_setting(SETTING, {"images": {key: {"ids": {"amd64": "sha256:old"}, "error": None}}})

    def status():
        c = next(c for c in state.db.get_node("node-a").snapshot["containers"] if c["name"] == "ops-agent")
        return container_update(c, "amd64", state.db.get_setting(SETTING))["status"]

    assert status() == "update"
    state.connections["node-a"] = FakeAgent(
        state, {"self_update": {"image_before": "sha256:new", "image_after": "sha256:new"}})
    job = asyncio.run(_start_self(state))
    [item] = job["items"]
    assert item["status"] == "unchanged" and "newest image" in item["note"]
    assert status() == "current"
    # Digest-pinned, unknown and erroring images are left alone.
    assert not record_pulled(state.db, image + "@sha256:" + "a" * 64, "amd64", "sha256:x")
    assert not record_pulled(state.db, "example/other:1", "amd64", "sha256:x")
    assert not record_pulled(state.db, image, "amd64", "sha256:new")  # already known
