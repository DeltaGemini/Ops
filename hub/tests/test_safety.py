# SPDX-License-Identifier: AGPL-3.0-or-later
"""What holds an automatic update back, and what lets it through early."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from ops_hub import exploited, jobs, policies, safety, scans
from ops_hub.models import ScanResult

from .test_commands import FakeAgent
from .test_policies import KEY, LATEST
from .test_scans import WKEY

DAY = 86400.0
OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64
BAD = "CVE-2026-0666"  # on the list of exploited ones


def _check(state, manifest):
    """What an update check found: web's tag points to `manifest`."""
    state.db.set_setting("image_updates", {"checked_at": 1.0, "images": {
        "docker.io/example/web:latest|amd64": {
            "image": "example/web", "registry": "docker.io", "repository": "example/web", "tag": "latest",
            "arch": "amd64", "ids": {"index": None, "manifest": manifest, "config": None},
            "newer": [], "major": [], "error": None}}})


def _scan(state, digest, crit=(), high=(), ok=True, counts=None):
    vulns = [{"id": i, "severity": s, "package": "lib"} for s, ids in (("critical", crit), ("high", high)) for i in ids]
    assert state_scans(state).record("scanner", ScanResult.model_validate({
        "digest": digest, "ok": ok, "os": "debian 12", "scanner": {"name": "trivy", "version": "0.76.2"},
        "counts": counts or {"critical": len(crit), "high": len(high)}, "vulns": vulns}))


def state_scans(state):
    return scans.Scans(state)


@pytest.fixture
def lab(state, monkeypatch):
    """node-a runs lab:latest on OLD, with auto-all and a scanner worker."""
    monkeypatch.setattr(jobs, "HEALTH_POLL", 0.01)
    monkeypatch.setattr(jobs, "HEALTH_WAIT", 0.05)
    state.db.add_node("node-a", KEY)
    state.db.set_agent_info("node-a", {"agent_version": "test", "executor": True})
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": [
        {"id": "2", "name": "web", "image": "example/web:latest", "image_id": OLD, "labels": {},
         "state": "running", "status": "Up 1 minute"}]})
    state.connections["node-a"] = FakeAgent(state)
    policies.set_policy(state.db, LATEST, "auto-all")
    scans.add_worker(state.db, "scanner", WKEY)
    state.db.set_meta(exploited.META, json.dumps({"ids": [BAD], "at": time.time()}))
    state.sent = []

    class Notifier:
        configured = True

        def wants(self, kind):
            return True

        async def send(self, title, message, **kw):
            state.sent.append((title, message, kw.get("priority")))
            return True

    monkeypatch.setattr(state, "notifier", Notifier())
    _check(state, OLD)
    return state


def _verdict(state, now):
    asyncio.run(policies.refresh(state, now))
    items, _ = policies.pending(state)
    return policies.review(state, items, now)[LATEST]


def _run(state, now):
    async def go():
        job = await policies.run_automatic(state, now)
        await asyncio.gather(*state.jobs.tasks)
        return state.db.get_job(job["id"]) if job else None

    return asyncio.run(go())


def test_a_new_image_waits_then_installs(lab):
    t = time.time()
    _scan(lab, OLD)
    _check(lab, NEW)
    _scan(lab, NEW)
    assert _run(lab, t) is None
    assert _verdict(lab, t + 2 * DAY)["state"] == "waiting"
    job = _run(lab, t + 3 * DAY)
    assert job["status"] == "done" and "waiting period" in job["items"][0]["why"]


def test_a_replaced_image_starts_its_wait_again_but_not_forever(lab):
    safety.observe(lab.db, {"k": "a"}, set(), 0)
    safety.observe(lab.db, {"k": "b"}, set(), 2 * DAY)
    rec = safety.watched(lab.db)["k"]
    assert (rec["seen"], rec["behind"]) == (2 * DAY, 0)
    item, facts = {}, {"from": None, "to": None, "breaking": []}
    assert safety.decide(item, {**rec, "facts": facts}, None, 3, 4 * DAY)["state"] == "waiting"
    late = {"seen": 9 * DAY, "behind": 0, "facts": facts}
    assert safety.decide(item, late, None, 3, 9.4 * DAY)["state"] == "waiting"
    assert safety.decide(item, late, None, 3, 9.5 * DAY)["state"] == "ready"
    # A check that failed keeps the record; being up to date drops it.
    safety.observe(lab.db, {}, set(), 3 * DAY)
    assert "k" in safety.watched(lab.db)
    safety.observe(lab.db, {}, {"k"}, 3 * DAY)
    assert safety.watched(lab.db) == {}


def test_an_exploited_vulnerability_skips_the_wait(lab):
    _scan(lab, OLD, high=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    job = _run(lab, time.time())
    assert job["status"] == "done" and BAD in job["items"][0]["why"]


def test_another_critical_fix_waits_one_day(lab):
    t = time.time()
    _scan(lab, OLD, crit=["CVE-2026-0001"])
    _check(lab, NEW)
    _scan(lab, NEW)
    assert _verdict(lab, t)["state"] == "waiting"
    v = _verdict(lab, t + DAY)
    assert v["state"] == "ready" and not v["urgent"]


def test_an_incomplete_scan_proves_no_fix(lab):
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW, counts={"critical": 3, "high": 0})
    v = _verdict(lab, time.time())
    assert not v["urgent"] and v["state"] == "waiting"


def test_new_critical_vulnerabilities_are_held(lab):
    t = time.time()
    _scan(lab, OLD)
    _check(lab, NEW)
    _scan(lab, NEW, crit=["CVE-2026-0002"])
    assert _run(lab, t) is None and lab.sent == []  # told once the wait is over: the next image may fix it
    assert _run(lab, t + 3 * DAY) is None and _run(lab, t + 4 * DAY) is None
    [(title, text, _)] = lab.sent
    assert "held" in title and "CVE-2026-0002" in text


@pytest.mark.parametrize("facts,why", [
    ({"from": "2.9.1", "to": "3.0.0", "breaking": []}, "major version"),
    ({"from": "2.9.1", "to": "2.10.0", "breaking": ["v2.10.0"]}, "breaking changes"),
])
def test_urgent_but_risky_is_held_and_told_at_once(lab, monkeypatch, facts, why):
    monkeypatch.setattr(safety, "look_up", lambda *_: {**facts, "retry": False})
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    t = time.time()
    assert _run(lab, t) is None and _run(lab, t + 60) is None
    [(title, text, priority)] = lab.sent
    assert "Urgent" in title and priority == "high" and why in text and BAD in text


def test_an_unscanned_image_is_neither_urgent_nor_safe(lab):
    t = time.time()
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    v = _verdict(lab, t)
    assert v["state"] == "waiting" and not v["urgent"]
    assert _verdict(lab, t + 3 * DAY)["state"] == "held"
    _scan(lab, NEW, ok=False)
    assert "couldn't be scanned" in _verdict(lab, t + 3 * DAY)["text"]


def test_without_a_worker_only_the_wait_applies(lab):
    scans.remove_worker(lab.db, "scanner")
    _check(lab, NEW)
    t = time.time()
    assert _verdict(lab, t)["state"] == "waiting"
    assert _verdict(lab, t + 3 * DAY)["state"] == "ready"


def test_urgent_updates_on_manual_containers_are_told_not_installed(lab):
    policies.set_policy(lab.db, LATEST, "manual")
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    assert _run(lab, time.time()) is None
    assert len(lab.sent) == 1 and BAD in lab.sent[0][1]
    assert _verdict(lab, time.time())["state"] == "manual"


def test_urgent_updates_keep_to_the_window_and_say_so(lab):
    hour = time.localtime().tm_hour
    policies.set_window(lab.db, ((hour + 2) % 24, (hour + 3) % 24))
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    assert _run(lab, time.time()) is None
    assert "time window" in lab.sent[0][1]


def test_a_tag_that_moved_since_the_check_is_not_installed(lab, monkeypatch):
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    results = lab.db.get_setting("image_updates")
    results["images"]["docker.io/example/web:latest|amd64"]["digest"] = NEW
    lab.db.set_setting("image_updates", results)
    monkeypatch.setattr(policies.Client, "head_digest", lambda *_: "sha256:" + "f" * 64)
    assert _run(lab, time.time()) is None
    monkeypatch.setattr(policies.Client, "head_digest", lambda *_: NEW)
    assert _run(lab, time.time()) is not None


def test_the_running_images_scan_is_kept_and_survives_a_failed_rescan(lab):
    _scan(lab, OLD, crit=[BAD])
    _check(lab, NEW)
    _scan(lab, NEW)
    assert set(scans.scans(lab.db)) == {OLD, NEW} and set(scans.outrun(lab.db)) == {OLD}
    _scan(lab, OLD, ok=False)
    assert scans.scans(lab.db)[OLD]["ok"]
    # Once the container runs the new image, the old scan goes.
    snap = lab.db.get_node("node-a").snapshot
    snap["containers"][0]["image_id"] = NEW
    lab.db.set_snapshot("node-a", snap)
    _scan(lab, NEW)
    assert set(scans.scans(lab.db)) == {NEW}


def test_scans_from_before_learn_their_ids(lab):
    lab.db.set_setting(scans.SCANS_SETTING, {OLD: {"ok": True, "scanned_at": 1.0, "counts": {}, "vulns": []}})
    scans.remember_ids(lab.db)
    _check(lab, NEW)
    assert set(scans.outrun(lab.db)) == {OLD}


def test_exploited_list(state, monkeypatch):
    monkeypatch.undo()
    ids = [f"CVE-2026-{i:04d}" for i in range(600)]
    body = json.dumps({"vulnerabilities": [{"cveID": i} for i in ids]}).encode()

    def answer(status, data):
        monkeypatch.setattr(exploited.registry, "_open", lambda *_: exploited.registry._Response(status, {}, data))

    answer(200, body)
    exploited.refresh(state, 1e9)
    assert exploited.known(state.db) == frozenset(ids)
    answer(200, b'{"vulnerabilities": []}')  # broken: the last list stays
    exploited.refresh(state, 1e9 + 2 * DAY)
    assert len(exploited.known(state.db)) == 600


def test_look_up_versions_and_breaking_notes(state, monkeypatch):
    real = safety.__dict__["look_up"]
    monkeypatch.undo()
    assert safety.look_up is not real
    monkeypatch.setattr(safety.Client, "labels", lambda *_: {"org.opencontainers.image.version": "2.1.0"})
    monkeypatch.setattr(state.release_notes, "releases", lambda *_: [
        {"tag_name": "v3.0.0", "body": "Breaking change: gone"},  # newer than the image: not in it
        {"tag_name": "v2.1.0", "body": "Breaking change: new config"}, {"tag_name": "v2.0.0", "body": ""}])
    c = {"image": "example/web:latest", "labels": {"org.opencontainers.image.version": "2.0.0"}}
    facts = safety.look_up(state, c, {"source": "https://github.com/example/web", "status": "update"},
                           {"ids": {"config": NEW}})
    assert (facts["from"], facts["to"], facts["breaking"]) == ("2.0.0", "2.1.0", ["v2.1.0"])
    assert safety._major("2026.12.1") is None and safety._major("v3.1") == 3


def test_api(lab, admin, monkeypatch):
    monkeypatch.setattr(safety, "look_up", lambda *_: {"from": "1.0", "to": "2.0", "breaking": ["v2.0"], "retry": False})
    _scan(lab, OLD, crit=[BAD, "CVE-2026-0001"])
    _check(lab, NEW)
    _scan(lab, NEW, crit=["CVE-2026-0003"])
    r = admin.post("/api/v1/updates/preview", json={"keys": [LATEST]})
    lines = r.json()["items"][0]["highlights"]
    assert [h["tone"] for h in lines] == ["critical", "critical", "warning", "warning", "healthy"]
    assert BAD in lines[0]["text"] and "CVE-2026-0003" in lines[1]["text"]
    body = admin.get("/api/v1/updates").json()
    assert body["auto_wait"] == 3
    assert body["items"][0]["safety"]["state"] == "held" and body["items"][0]["safety"]["urgent"]
    assert admin.put("/api/v1/updates/wait", json={"days": 7}).json() == {"auto_wait": 7}
    assert admin.put("/api/v1/updates/wait", json={"days": 31}).status_code == 422


def test_a_single_container_is_put_back_when_it_fails(lab):
    snap = lab.db.get_node("node-a").snapshot
    snap["containers"][0].update(state="exited", status="Exited (1) 1 second ago")
    lab.db.set_snapshot("node-a", snap)

    async def go():
        job = lab.jobs.start("update", [LATEST])
        await asyncio.gather(*lab.jobs.tasks)
        return lab.db.get_job(job["id"])["items"][0]

    item = asyncio.run(go())
    assert item["status"] == "unhealthy" and "put back" in item["note"]
    assert [s["command"] for s in item["steps"]] == ["pull_image", "redeploy_stack", "health", "rollback"]


def test_a_container_that_stops_soon_after_starting_is_not_healthy(lab, monkeypatch):
    monkeypatch.setattr(jobs, "HEALTH_WAIT", 0.3)
    states = iter(["running", "running", "exited"])
    monkeypatch.setattr(jobs, "container_state", lambda *_: {"state": next(states, "exited"), "status": ""})
    assert not asyncio.run(lab.jobs._health("node-a", "web", stable=0.2))[0]
    monkeypatch.setattr(jobs, "container_state", lambda *_: {"state": "running", "status": "Up"})
    assert asyncio.run(lab.jobs._health("node-a", "web", stable=0.1))[0]
