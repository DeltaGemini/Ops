# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update policies and the automatic updates the primary runs from them."""

from __future__ import annotations

import asyncio
import base64
import json
import time

from ops_hub import commands, jobs, policies, safety
from ops_hub.registry import parse_ref
from ops_hub.updates import SETTING as RESULTS
from ops_hub.updates import image_key

from .test_commands import FakeAgent

KEY = "opsn_test-key"
VERSIONED = "container:node-a/app"  # example/app:1.2
LATEST = "container:node-a/web"  # example/web:latest


def _setup(state, executor=True, moved=True):
    """node-a runs app (a version tag) and web (latest); the registry has a
    new image for both tags when `moved`."""
    state.db.add_node("node-a", KEY)
    state.db.set_agent_info("node-a", {"agent_version": "test", "executor": executor})
    containers = [
        {"id": "1", "name": "app", "image": "example/app:1.2", "image_id": "sha256:app-old",
         "labels": {}, "state": "running", "status": "Up 1 minute"},
        {"id": "2", "name": "web", "image": "example/web:latest", "image_id": "sha256:web-old",
         "labels": {}, "state": "running", "status": "Up 1 minute"},
    ]
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": containers})
    images = {}
    for c in containers:
        ref = parse_ref(c["image"])
        top = f"sha256:{c['name']}-{'new' if moved else 'old'}"
        images[image_key(ref, "amd64")] = {
            "image": ref.name, "tag": ref.tag, "checked_at": time.time(), "error": None,
            "ids": {"index": None, "manifest": top, "config": top}, "newer": [], "major": [],
        }
    safety.set_wait(state.db, 0)  # test_safety.py covers the waiting period
    state.db.set_setting(RESULTS, {"checked_at": time.time(), "images": images})
    state.connections["node-a"] = FakeAgent(state)


def _run(state):
    async def go():
        job = await policies.run_automatic(state)
        if state.jobs.tasks:
            await asyncio.gather(*state.jobs.tasks)
        return state.db.get_job(job["id"]) if job else None

    return asyncio.run(go())


def _commands(state):
    return [json.loads(base64.b64decode(m["envelope"]["payload"]))["command"]
            for m in state.connections["node-a"].sent]


def test_manual_is_the_default_and_never_runs(state):
    _setup(state)
    assert policies.get_policies(state.db) == {}
    assert _run(state) is None
    assert state.connections["node-a"].sent == []


def test_set_policy_keeps_only_non_default(state):
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    policies.set_policy(state.db, LATEST, "auto-all")
    assert policies.get_policies(state.db) == {VERSIONED: "auto-patch", LATEST: "auto-all"}
    policies.set_policy(state.db, LATEST, "manual")
    assert policies.get_policies(state.db) == {VERSIONED: "auto-patch"}


def test_auto_patch_follows_version_tags_only(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state)
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    policies.set_policy(state.db, LATEST, "auto-patch")
    job = _run(state)
    assert job["automatic"] and job["kind"] == "update" and job["status"] == "done"
    assert [i["key"] for i in job["items"]] == [VERSIONED]
    assert _commands(state) == ["preview", "preview", "pull_image", "redeploy_stack"]


def test_auto_all_follows_latest_too(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state)
    policies.set_policy(state.db, LATEST, "auto-all")
    job = _run(state)
    assert [i["key"] for i in job["items"]] == [LATEST]


def test_each_new_image_is_tried_once(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state)
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    assert _run(state) is not None
    # The agent hasn't reported the new image yet: no second attempt.
    assert _run(state) is None
    # The registry has another new image: tried again.
    results = state.db.get_setting(RESULTS)
    key = image_key(parse_ref("example/app:1.2"), "amd64")
    results["images"][key]["ids"]["manifest"] = "sha256:app-newer"
    state.db.set_setting(RESULTS, results)
    assert _run(state) is not None


def test_nothing_new_means_nothing_runs(state):
    _setup(state, moved=False)
    policies.set_policy(state.db, VERSIONED, "auto-all")
    assert _run(state) is None


def test_offline_or_no_executor_waits_for_the_next_check(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state, executor=False)
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    assert _run(state) is None
    state.db.set_agent_info("node-a", {"executor": True})
    assert _run(state) is not None  # not marked as tried while it couldn't run


def test_skips_when_no_rollback_copy_is_possible(state):
    _setup(state)
    state.connections["node-a"] = FakeAgent(state, {"preview": {"no_rollback": True, "note": "gone"}})
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    job = _run(state)
    assert job["status"] == "skipped"
    assert job["items"][0]["status"] == "skipped" and "rollback" in job["items"][0]["note"]
    assert "pull_image" not in _commands(state)


def test_standby_never_runs_automatic_updates(make_state):
    standby = make_state(role="standby")
    _setup(standby)
    policies.set_policy(standby.db, VERSIONED, "auto-all")
    assert _run(standby) is None
    assert standby.connections["node-a"].sent == []


def test_waits_while_another_job_runs(state):
    _setup(state)
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    state.db.save_job({"id": "busy", "kind": "update", "created_at": 1.0, "finished_at": None,
                       "status": "running", "items": []})
    assert _run(state) is None


def test_automatic_success_is_announced(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state)
    sent = []

    class Notifier:
        configured = True

        async def send(self, title, message, **kw):
            sent.append((title, message, kw.get("priority")))

    monkeypatch.setattr(state, "notifier", Notifier())
    policies.set_policy(state.db, VERSIONED, "auto-patch")
    _run(state)
    assert sent == [("Updated automatically", "app on node-a.", "low")]


def test_policy_notes():
    c = {"image": "example/web:latest"}
    assert policies.auto_note("manual", c, {"status": "update", "tag": "latest"}) is None
    assert "auto-all" in policies.auto_note("auto-patch", c, {"status": "update", "tag": "latest"})
    assert policies.auto_note("auto-all", c, {"status": "update", "tag": "latest"}) is None
    assert "deploy backend" in policies.auto_note("auto-all", {"image": "x/y:1.2"}, {"status": "newer", "tag": "1.2"})
    assert "own agent" in policies.auto_note("auto-all", {"image": "x/ops-hub:0.5"}, {"status": "update"})
    assert "ops.updates=off" in policies.auto_note("auto-all", c, None)


def test_api_policy(state, admin):
    _setup(state)
    items = {i["key"]: i for i in admin.get("/api/v1/updates").json()["items"]}
    assert items[VERSIONED]["policy"] == "manual" and items[VERSIONED]["policy_note"] is None
    r = admin.put("/api/v1/updates/policy", json={"key": LATEST, "policy": "auto-patch"})
    assert r.status_code == 200 and "auto-all" in r.json()["policy_note"]
    items = {i["key"]: i for i in admin.get("/api/v1/updates").json()["items"]}
    assert items[LATEST]["policy"] == "auto-patch"
    assert admin.put("/api/v1/updates/policy", json={"key": LATEST, "policy": "sometimes"}).status_code == 422
    assert admin.put("/api/v1/updates/policy",
                     json={"key": "container:node-a/nope", "policy": "auto-all"}).status_code == 404


def test_api_policy_refuses_ops_itself(state, admin):
    _setup(state)
    snap = state.db.get_node("node-a").snapshot
    snap["containers"].append({"id": "3", "name": "ops-agent", "image": "ghcr.io/example/ops-agent:0.5",
                               "labels": {}, "state": "running", "status": "Up"})
    state.db.set_snapshot("node-a", snap)
    r = admin.put("/api/v1/updates/policy", json={"key": "container:node-a/ops-agent", "policy": "auto-all"})
    assert r.status_code == 409


def test_scanners_get_a_warning_not_a_lock(state, admin):
    assert commands.is_scanner_image("ghcr.io/aquasecurity/trivy:0.76.2@sha256:" + "a" * 64)
    assert commands.is_scanner_image("aquasec/trivy:latest")
    assert commands.is_scanner_image("docker.io/anchore/grype")
    assert not commands.is_scanner_image("example/trivy-dashboard:1")
    assert not commands.is_scanner_image("example/app:1")
    _setup(state)
    snap = state.db.get_node("node-a").snapshot
    snap["containers"].append({"id": "4", "name": "trivy", "image": "aquasec/trivy:latest", "labels": {},
                               "state": "exited", "status": "Exited (0)"})
    state.db.set_snapshot("node-a", snap)
    key = "container:node-a/trivy"
    items = {i["key"]: i for i in admin.get("/api/v1/updates").json()["items"]}
    assert items[key]["policy_fixed"] is None and items[key]["policy_warning"] is None
    r = admin.put("/api/v1/updates/policy", json={"key": key, "policy": "auto-all"})
    assert r.status_code == 200 and "compromised" in r.json()["policy_warning"]
    items = {i["key"]: i for i in admin.get("/api/v1/updates").json()["items"]}
    assert "compromised" in items[key]["policy_warning"]
    assert policies.auto_note("auto-all", {"image": "aquasec/trivy:latest"}, {"status": "update"}) is None


def test_digest_pinned_images_say_why_auto_cant_move_them():
    note = policies.auto_note("auto-all", {"image": "aquasec/trivy:0.76.2@sha256:" + "a" * 64},
                              {"status": "update", "tag": "0.76.2"})
    assert note and "pinned by digest" in note


def test_policies_travel_with_the_setup(state, tmp_path):
    from ops_hub.db import Database

    policies.set_policy(state.db, VERSIONED, "auto-patch")
    standby = Database(tmp_path / "standby.db")
    standby.import_setup(state.db.export_setup())
    assert policies.get_policies(standby) == {VERSIONED: "auto-patch"}
    standby.close()


def _hour(h: int) -> float:
    return time.mktime((2026, 12, 10, h, 15, 0, 0, 0, -1))


def test_window_holds_automatic_updates(state, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    _setup(state)
    policies.set_policy(state.db, LATEST, "auto-all")
    policies.set_window(state.db, (3, 5))
    assert asyncio.run(policies.run_automatic(state, now=_hour(14))) is None
    assert state.db.list_jobs() == []

    async def inside():
        job = await policies.run_automatic(state, now=_hour(4) + 86400)
        await asyncio.gather(*state.jobs.tasks)
        return job

    assert asyncio.run(inside())["automatic"]


def test_window_past_midnight_and_validation(state):
    policies.set_window(state.db, (23, 2))
    assert policies.get_window(state.db) == (23, 2)
    from ops_hub.scans import in_window

    assert in_window((23, 2), _hour(0)) and in_window((23, 2), _hour(23)) and not in_window((23, 2), _hour(2))
    for bad in ((5, 5), (24, 3), (0, 24 + 1)):
        try:
            policies.set_window(state.db, bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    policies.set_window(state.db, None)
    assert policies.get_window(state.db) is None


def test_snoozed_nodes_wait(state):
    _setup(state)
    policies.set_policy(state.db, LATEST, "auto-all")
    asyncio.run(policies.refresh(state, time.time()))
    state.db.set_setting("snoozed_nodes", {"node-a": time.time() + 3600})
    assert policies.candidates(state) == []
    state.db.set_setting("snoozed_nodes", {})
    assert [k for k, _ in policies.candidates(state)] == [LATEST]


def test_api_window(state, admin):
    assert admin.get("/api/v1/updates").json()["auto_window"] is None
    r = admin.put("/api/v1/updates/window", json={"start": 3, "end": 5})
    assert r.status_code == 200 and r.json()["auto_window"] == {"start": 3, "end": 5}
    assert admin.get("/api/v1/updates").json()["auto_window"] == {"start": 3, "end": 5}
    assert admin.put("/api/v1/updates/window", json={"start": 3}).status_code == 422
    assert admin.put("/api/v1/updates/window", json={"start": 4, "end": 4}).status_code == 422
    assert admin.put("/api/v1/updates/window", json={}).json()["auto_window"] is None


def test_monitor_looks_every_ten_minutes(state, monkeypatch):
    from ops_hub.monitor import Monitor

    started = []

    async def fake(st, now=None):
        started.append(now)

    monkeypatch.setattr(policies, "run_automatic", fake)
    m = Monitor(state)
    m.check_auto_updates(_hour(3))  # no policies and no scanner: nothing to look at
    policies.set_policy(state.db, LATEST, "auto-all")

    async def go():
        m.check_auto_updates(_hour(14))
        await asyncio.sleep(0)
        m.check_auto_updates(_hour(15))
        await asyncio.sleep(0)
        m.check_auto_updates(_hour(15) + 60)  # too soon for another look
        await asyncio.sleep(0)

    asyncio.run(go())
    assert started == [_hour(14), _hour(15)]
