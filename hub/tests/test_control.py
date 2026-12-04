# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manual takeover on the standby and handing control back on the primary."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from ops_hub import agents, control, replication
from ops_hub.app import create_apps
from ops_hub.config import Settings
from ops_hub.state import HubState

from .conftest import PASSWORD

PEER_KEY = "opsp_test-peer-key"


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """A primary (hub-a) and a standby (hub-b) whose check-ins reach the
    primary's real agent endpoint."""
    monkeypatch.setattr(agents, "MIN_REQUEST_GAP", 0.0)
    pw = tmp_path / "pw"
    pw.write_text(PASSWORD + "\n")
    key = tmp_path / "peer_key"
    key.write_text(PEER_KEY + "\n")
    a = HubState.create(Settings(hub_name="hub-a", data_dir=tmp_path / "a", admin_password_file=pw))
    b = HubState.create(
        Settings(role="standby", hub_name="hub-b", data_dir=tmp_path / "b", admin_password_file=pw,
                 primary_url="https://192.0.2.10:8443", primary_fingerprint="sha256:x", peer_key_file=key)
    )
    a.db.add_peer("hub-b", PEER_KEY)
    a.db.set_setting("theme", "occupation")
    peer = TestClient(create_apps(a)[1])
    up = {"a": True}

    def fake_get(url, fp, k, path, headers, method="GET", body=None):
        if not up["a"]:
            raise replication.ReplicaError("can't reach the primary: timed out")
        r = peer.request(method, path, content=body, headers={"Authorization": f"Bearer {k}", **headers})
        if r.status_code != 200:
            raise replication.ReplicaError(f"primary answered {r.status_code}: {r.text}")
        return r.content, dict(r.headers)

    monkeypatch.setattr(replication, "peer_get", fake_get)
    return a, b, up


def _login(state):
    web = TestClient(create_apps(state)[0])
    assert web.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    return web


def test_normal_roles(pair):
    a, b, _ = pair
    b.replicator.sync_once()
    assert a.role == "primary" and a.writable and b.role == "standby" and not b.writable
    assert b.db.get_setting("theme") == "occupation"
    assert control.status(a)["event"] is None


def test_full_takeover_and_hand_back(pair):
    a, b, up = pair
    b.replicator.sync_once()

    # The primary goes away; someone takes over on the standby.
    up["a"] = False
    web_b = _login(b)
    assert web_b.post("/api/v1/control/take-over", json={}).status_code == 422
    r = web_b.post("/api/v1/control/take-over", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "primary" and r.json()["term"] == 2
    assert b.writable and b.db.term == 2
    # Changes are made on the standby while it is in control.
    assert web_b.put("/api/v1/theme", json={"theme": "light"}).status_code == 200
    b.db.save_job({"id": "j1", "kind": "update", "created_at": control.control(b.db)["at"] + 1,
                   "finished_at": None, "status": "done", "items": [], "takeover": True})

    # The primary comes back and still thinks it is in control, until the
    # standby's next check-in tells it otherwise.
    up["a"] = True
    assert a.writable
    b.replicator.sync_once()
    assert not a.writable and a.role == "standby" and a.db.term == 2
    st = control.status(a)
    assert st["event"] == "superseded" and st["other"] == "hub-b"
    # The same check-in carried the standby's setup and history across.
    assert a.db.get_setting("theme") == "light"
    assert a.db.get_job("j1") is not None and st["jobs_during"] == 1
    assert st["copied_at"] is not None
    # The returning primary can't send commands or change anything.
    assert "takeover" in a.commands.can_send("node-a")
    web_a = _login(a)
    assert web_a.put("/api/v1/theme", json={"theme": "dark"}).status_code == 409
    # Nothing new to send: the next check-in doesn't send the copy again.
    calls = []
    real = replication.peer_get
    replication.peer_get = lambda *args, **kw: (calls.append(args[3]), real(*args, **kw))[1]
    try:
        b.replicator.sync_once()
    finally:
        replication.peer_get = real
    assert calls == [replication.CHECKIN_PATH]

    # Control is handed back on the primary.
    assert web_a.post("/api/v1/control/take-over", json={"confirm": True}).status_code == 409
    r = web_a.post("/api/v1/control/hand-back", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert a.writable and a.db.term == 3
    assert control.status(a)["takeover"]["other"] == "hub-b"
    # The standby steps down at its next check-in and copies from the primary again.
    b.replicator.sync_once()
    assert not b.writable and b.db.term == 3 and control.status(b)["event"] == "handed_back"
    assert web_a.put("/api/v1/theme", json={"theme": "dark"}).status_code == 200
    b.replicator.sync_once()
    assert b.db.get_setting("theme") == "dark"


def test_only_the_right_hub_can_take_over_or_hand_back(pair):
    a, b, _ = pair
    web_a, web_b = _login(a), _login(b)
    assert web_a.post("/api/v1/control/take-over", json={"confirm": True}).status_code == 409
    assert web_a.post("/api/v1/control/hand-back", json={"confirm": True}).status_code == 409  # already in control
    assert web_b.post("/api/v1/control/hand-back", json={"confirm": True}).status_code == 409
    assert TestClient(create_apps(b)[0]).post("/api/v1/control/take-over", json={"confirm": True}).status_code == 401


def test_takeover_term_beats_every_term_seen(pair):
    a, b, _ = pair
    a.db.set_meta("term", "7")
    b.replicator.sync_once()
    data = control.take_over(b)
    assert data["term"] == 8


def test_primary_refuses_copies_unless_superseded(pair):
    a, b, _ = pair
    peer = TestClient(create_apps(a)[1])
    copy = {"term": 5, "setup": a.db.export_setup(), "jobs": []}
    r = peer.post(replication.COPY_PATH, content=json.dumps(copy), headers={"Authorization": f"Bearer {PEER_KEY}"})
    assert r.status_code == 409
    assert peer.post(replication.COPY_PATH, content="{}").status_code == 401


def test_a_stale_check_in_never_raises_a_hub(pair):
    a, b, _ = pair
    # A standby claiming control with a lower term doesn't affect the primary.
    a.db.set_meta("term", "4")
    assert not control.should_step_down(a, "primary", 3)
    assert not control.should_step_down(a, "standby", 9)
    # An equal term is won by the configured primary.
    assert control.should_step_down(a, "primary", 5)
    assert not control.should_step_down(a, "primary", 4)


def test_jobs_during_takeover_are_marked(pair):
    a, b, _ = pair
    control.take_over(b)
    # Jobs started on the standby carry the takeover mark and the term.
    async def go():
        started = b.jobs.start("update", [])
        await asyncio.gather(*b.jobs.tasks)
        return started

    started = asyncio.run(go())
    assert started["takeover"] is True and started["term"] == b.db.term and started["hub"] == "hub-b"


def test_hub_info_reports_control(pair):
    a, b, _ = pair
    control.take_over(b)
    hub = _login(b).get("/api/v1/dashboard").json()["hub"]
    assert hub["role"] == "primary" and hub["writable"] is True
    assert hub["control"]["configured_role"] == "standby" and hub["control"]["event"] == "took_over"


def test_cli_follows_the_acting_role(pair, capsys):
    from ops_hub.cli import _primary_only

    a, b, _ = pair
    assert not _primary_only(b.settings)
    control.take_over(b)
    assert _primary_only(b.settings)
