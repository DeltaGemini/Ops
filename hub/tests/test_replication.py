# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from ops_hub import replication
from ops_hub.app import create_apps
from ops_hub.db import SCHEMA_VERSION, Database, SchemaTooNew
from ops_hub.monitor import Monitor
from ops_hub.replication import CHECKIN_PATH, SETUP_PATH, ReplicaError, peer_get
from ops_hub.tlscert import ensure_certificate, fingerprint

from .test_health import _FakeNtfy, ntfy_server  # noqa: F401 - fixture

NODE_KEY = "opsn_test-node-key"
PEER_KEY = "opsp_test-peer-key"


def test_primary_answers_check_ins_and_serves_the_setup(state):
    state.db.add_node("node-a", NODE_KEY, "192.0.2.10")
    state.db.add_peer("standby", PEER_KEY)
    state.db.set_setting("theme", "occupation")
    agent = TestClient(create_apps(state)[1])

    for path in (CHECKIN_PATH, SETUP_PATH):
        assert agent.get(path).status_code == 401
        assert agent.get(path, headers={"Authorization": "Bearer opsp_wrong"}).status_code == 401
        assert agent.get(path, headers={"Authorization": f"Bearer {NODE_KEY}"}).status_code == 401

    version = state.db.setup_version()
    r = agent.get(
        CHECKIN_PATH,
        headers={
            "Authorization": f"Bearer {PEER_KEY}",
            "X-Ops-Hub-Name": "hub-b",
            "X-Ops-Peer-Interval": "60",
            "X-Ops-Setup-Version": version,
        },
    )
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"hub_name": "hub", "version": r.json()["version"], "term": 1, "role": "primary",
                        "setup_version": version, "copy_version": None}
    peer = state.db.list_peers()[0]
    assert peer["last_seen"] and peer["info"]["hub_name"] == "hub-b" and peer["info"]["in_sync"] is True

    setup = agent.get(SETUP_PATH, headers={"Authorization": f"Bearer {PEER_KEY}"}).json()
    assert setup["schema"] == SCHEMA_VERSION and setup["settings"]["theme"] == '"occupation"'
    assert [n["name"] for n in setup["nodes"]] == ["node-a"]
    assert "snapshot" not in setup["nodes"][0] and "samples" not in setup  # no live data or history

    # Asking again straight away is refused.
    assert agent.get(CHECKIN_PATH, headers={"Authorization": f"Bearer {PEER_KEY}"}).status_code == 429


def test_standby_answers_no_peers(make_state):
    state = make_state(role="standby")
    state.db.add_peer("other", PEER_KEY)
    agent = TestClient(create_apps(state)[1])
    assert agent.get(CHECKIN_PATH, headers={"Authorization": f"Bearer {PEER_KEY}"}).status_code == 409


def test_import_setup_keeps_live_data_and_history(tmp_path):
    primary = Database(tmp_path / "primary.db")
    primary.add_node("node-a", NODE_KEY, "192.0.2.10")
    primary.add_node("node-b", "opsn_b")
    primary.set_node_prefs("node-a", {"temp_max": 80})
    primary.set_setting("layout", {"version": 1, "groups": ["from primary"]})
    primary.set_widget_config("container:node-a/web", "http://192.0.2.10:8080", "sealed", False)

    standby = Database(tmp_path / "standby.db")
    standby.add_node("node-a", "opsn_old-key")
    standby.add_node("node-z", "opsn_z")  # removed on the primary since
    standby.store_metrics("node-a", {"cpu": 42}, {"cpu": 42.0}, 2000)
    standby.store_metrics("node-z", {"cpu": 1}, {"cpu": 1.0}, 2000)
    standby.set_setting("theme", "stale")
    standby.set_widget_config("container:node-z/x", None, None, False)

    standby.import_setup(primary.export_setup())
    assert standby.setup_version() == primary.setup_version()
    nodes = {n.name: n for n in standby.list_nodes()}
    assert set(nodes) == {"node-a", "node-b"}
    assert nodes["node-a"].metrics == {"cpu": 42} and nodes["node-a"].metrics_at == 2000.0  # its own live data
    assert nodes["node-a"].address == "192.0.2.10" and nodes["node-a"].prefs == {"temp_max": 80}
    assert standby.node_for_key(NODE_KEY) == "node-a" and standby.node_for_key("opsn_old-key") is None
    assert [v for _, v in standby.series("node-a", 0, 10_000)["cpu"]] == [42.0]  # its own history
    assert standby.series("node-z", 0, 10_000) == {}
    assert standby.get_setting("layout")["groups"] == ["from primary"] and standby.get_setting("theme") is None
    assert list(standby.widget_configs()) == ["container:node-a/web"]

    # A key moving from one node to another doesn't trip the unique index.
    primary.remove_node("node-b")
    primary.set_node_key("node-a", "opsn_b")
    standby.import_setup(primary.export_setup())
    assert standby.node_for_key("opsn_b") == "node-a"


def test_import_refuses_a_newer_setup(tmp_path):
    db = Database(tmp_path / "x.db")
    with pytest.raises(SchemaTooNew):
        db.import_setup({"schema": SCHEMA_VERSION + 1, "settings": {}, "nodes": [], "widgets": []})


def _fake_primary(primary: Database, calls: list[str]):
    def fake_get(url, fp, key, path, headers, method="GET", body=None):
        calls.append(path)
        if path == CHECKIN_PATH:
            body = {"hub_name": "hub-a", "version": "0.3.0", "term": 1, "setup_version": primary.setup_version()}
        else:
            body = primary.export_setup()
        return json.dumps(body).encode(), {}

    return fake_get


def test_standby_copies_the_setup_only_when_it_changes(make_state, tmp_path, monkeypatch):
    primary = Database(tmp_path / "primary.db")
    primary.add_node("node-a", NODE_KEY)
    primary.set_setting("theme", "occupation")
    standby = make_state(role="standby", hub_name="hub-b")
    key_file = tmp_path / "peer_key"
    key_file.write_text(PEER_KEY + "\n")
    object.__setattr__(standby.settings, "peer_key_file", key_file)
    calls: list[str] = []
    monkeypatch.setattr(replication, "peer_get", _fake_primary(primary, calls))
    rep = standby.replicator

    assert rep.sync_once() is True
    assert standby.db.get_setting("theme") == "occupation" and standby.db.node_for_key(NODE_KEY) == "node-a"
    assert rep.status()["name"] == "hub-a" and rep.status()["reachable"] and rep.error is None
    assert standby.db.get_meta("primary_name") == "hub-a"  # kept across restarts

    assert rep.sync_once() is False  # nothing changed: check-in only
    assert calls == [CHECKIN_PATH, SETUP_PATH, CHECKIN_PATH]

    primary.set_setting("theme", "dark")
    assert rep.sync_once() is True and standby.db.get_setting("theme") == "dark"

    # Daily copy even without a change.
    assert rep.sync_once(now=time.time() + replication.SETUP_MAX_AGE + 1) is True

    # Agents report to the standby directly; that stays local.
    agent = TestClient(create_apps(standby)[1])
    with agent.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {NODE_KEY}"}) as ws:
        assert ws.receive_json()["role"] == "standby"
        ws.send_json({"type": "metrics", "cpu": 55.5, "temps": [], "fans": [], "disks": []})
        ws.send_json({"type": "heartbeat"})
    assert standby.db.get_node("node-a").metrics["cpu"] == 55.5
    primary.set_setting("theme", "occupation")
    rep.sync_once()
    assert standby.db.get_node("node-a").metrics["cpu"] == 55.5


def test_dashboard_shows_peer_status(state, admin):
    state.db.add_peer("standby", PEER_KEY)
    state.db.touch_peer("standby", {"hub_name": "hub-b", "interval": 60, "in_sync": True}, when=time.time() - 3600)
    hub = admin.get("/api/v1/dashboard").json()["hub"]
    s = hub["standbys"][0]
    assert s["name"] == "hub-b" and s["online"] is False and s["in_sync"] is True
    assert "standbys" not in admin.get("/api/v1/hub").json()  # public: no peer details
    alerts = admin.get("/api/v1/dashboard").json()["alerts"]
    assert {"kind": "standby_offline", "severity": "warning"}.items() <= alerts[0].items()


def test_primary_watches_its_standby(state, ntfy_server):  # noqa: F811
    from ops_hub.ntfy import Notifier

    state.notifier = Notifier(ntfy_server, "ops-alerts", None)
    state.db.add_peer("standby", PEER_KEY)
    now = time.time()
    state.db.touch_peer("standby", {"hub_name": "hub-b", "interval": 60}, when=now - 600)
    monitor = Monitor(state, started_at=now - 1000)
    asyncio.run(monitor.tick(now))
    assert "hub:standby" in state.db.open_outages()
    state.db.touch_peer("standby", {"hub_name": "hub-b", "interval": 60}, when=now)
    asyncio.run(monitor.tick(now + 1))
    assert state.db.open_outages() == {}
    titles = [r["headers"]["Title"] for r in _FakeNtfy.received]
    assert titles == ["Standby hub standby is offline", "Standby hub standby is back"]


def test_standby_alerts_only_while_the_primary_is_unreachable(make_state, ntfy_server):  # noqa: F811
    standby = make_state(role="standby", ntfy_url=ntfy_server, ntfy_topic="ops-alerts")
    standby.db.add_node("node-a", NODE_KEY)
    rep = standby.replicator
    now = time.time()
    monitor = Monitor(standby, started_at=now - 1000)

    # Primary fine, node offline: recorded on the standby, but no alert.
    rep.primary_name, rep.last_ok = "hub-a", now - 5
    standby.db.touch_node("node-a", now - 600)
    asyncio.run(monitor.tick(now))
    assert "node-a" in standby.db.open_outages()
    assert _FakeNtfy.received == []

    # Primary unreachable: the standby alerts about it, and about nodes.
    rep.last_ok, rep.error = now - 600, "can't reach the primary: Connection refused"
    standby.db.touch_node("node-a", now)
    asyncio.run(monitor.tick(now + 10))  # node back: the standby now says so
    rep.last_ok = now + 15
    asyncio.run(monitor.tick(now + 20))
    assert standby.db.open_outages() == {}
    titles = [r["headers"]["Title"] for r in _FakeNtfy.received]
    assert titles == ["Primary hub hub-a is unreachable", "node-a is back", "Primary hub hub-a is back"]


class _TLSServer:
    """A tiny HTTPS server with the hub's own certificate."""

    def __init__(self, tmp_path, body: bytes):
        cert, key = ensure_certificate(tmp_path / "tls")
        self.fingerprint = fingerprint(cert)
        self.requests: list[dict[str, str]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append(dict(self.headers))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Ops-Hub-Name", "hub-a")
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_requests_pin_the_fingerprint_before_sending_the_key(tmp_path):
    server = _TLSServer(tmp_path, b'{"ok": true}')
    try:
        with pytest.raises(ReplicaError, match="does not match"):
            peer_get(server.url, "sha256:" + "0" * 64, PEER_KEY, CHECKIN_PATH, {})
        assert server.requests == []  # the key never left
        body, headers = peer_get(server.url, server.fingerprint, PEER_KEY, CHECKIN_PATH, {"X-Ops-Peer-Interval": "60"})
        assert body == b'{"ok": true}' and headers["x-ops-hub-name"] == "hub-a"
        assert server.requests[0]["Authorization"] == f"Bearer {PEER_KEY}"
        assert server.requests[0]["X-Ops-Peer-Interval"] == "60"
    finally:
        server.close()
    with pytest.raises(ReplicaError, match="can't reach"):
        peer_get(server.url, server.fingerprint, PEER_KEY, CHECKIN_PATH, {})


def test_old_theme_ids_are_renamed_once(tmp_path):
    path = tmp_path / "hub.db"
    db = Database(path)
    db.set_setting("theme", "jefferies")
    db.set_meta("theme_names", "1")  # as a database from before 0.12
    db.close()
    db = Database(path)
    assert db.get_setting("theme") == "occupation"
    db.set_setting("theme", "jefferies")  # chosen after the rename
    db.close()
    db = Database(path)
    assert db.get_setting("theme") == "jefferies"
    db.close()


def test_import_renames_themes_from_an_older_primary(tmp_path):
    db = Database(tmp_path / "hub.db")
    db.import_setup({"schema": SCHEMA_VERSION, "settings": {"theme": '"console"'}, "nodes": [], "widgets": []})
    assert db.get_setting("theme") == "jefferies"
    setup = db.export_setup()
    db.import_setup(setup)
    assert db.get_setting("theme") == "jefferies"
    db.close()
