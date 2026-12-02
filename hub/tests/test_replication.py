# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import gzip
import sqlite3
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from ops_hub import replication
from ops_hub.app import create_apps
from ops_hub.db import SCHEMA_VERSION, Database
from ops_hub.monitor import Monitor
from ops_hub.replication import ReplicaError, fetch_replica, prepare_serving
from ops_hub.tlscert import ensure_certificate, fingerprint

from .test_health import _FakeNtfy, ntfy_server  # noqa: F401 - fixture

NODE_KEY = "opsn_test-node-key"
PEER_KEY = "opsp_test-peer-key"


def _replica_bytes(db: Database) -> bytes:
    return db.snapshot()


def _unpack(tmp_path, data: bytes) -> sqlite3.Connection:
    path = tmp_path / "copy.db"
    path.write_bytes(gzip.decompress(data))
    return sqlite3.connect(path)


def test_primary_serves_a_copy_to_known_peers(state, tmp_path):
    state.db.add_node("node-a", NODE_KEY, "192.0.2.10")
    state.db.add_peer("standby", PEER_KEY)
    agent = TestClient(create_apps(state)[1])

    assert agent.get("/peer/v1/replica").status_code == 401
    assert agent.get("/peer/v1/replica", headers={"Authorization": "Bearer opsp_wrong"}).status_code == 401
    assert agent.get("/peer/v1/replica", headers={"Authorization": f"Bearer {NODE_KEY}"}).status_code == 401

    r = agent.get(
        "/peer/v1/replica",
        headers={"Authorization": f"Bearer {PEER_KEY}", "X-Ops-Hub-Name": "hub-b", "X-Ops-Replica-Interval": "60"},
    )
    assert r.status_code == 200
    assert r.headers["x-ops-term"] == "1" and r.headers["cache-control"] == "no-store"
    copy = _unpack(tmp_path, r.content)
    assert copy.execute("SELECT name, address FROM nodes").fetchall() == [("node-a", "192.0.2.10")]
    peer = state.db.list_peers()[0]
    assert peer["last_seen"] and peer["info"]["hub_name"] == "hub-b" and peer["info"]["interval"] == 60

    # Asking again straight away is refused, to spare the primary's CPU.
    assert agent.get("/peer/v1/replica", headers={"Authorization": f"Bearer {PEER_KEY}"}).status_code == 429


def test_standby_does_not_serve_copies(make_state):
    state = make_state(role="standby")
    state.db.add_peer("other", PEER_KEY)
    agent = TestClient(create_apps(state)[1])
    assert agent.get("/peer/v1/replica", headers={"Authorization": f"Bearer {PEER_KEY}"}).status_code == 409


def test_prepare_serving_merges_what_agents_told_the_standby(tmp_path):
    primary = Database(tmp_path / "primary.db")
    primary.add_node("node-a", NODE_KEY)
    primary.add_node("node-b", "opsn_b")
    primary.touch_node("node-a", 1000.0)
    primary.touch_node("node-b", 5000.0)
    primary.store_metrics("node-a", {"cpu": 1}, {"cpu": 1.0}, 990)
    primary.set_setting("layout", {"version": 1, "groups": ["from primary"]})

    local = Database(tmp_path / "local.db")
    for name in ("node-a", "node-b"):
        local.ensure_node(name)
    local.store_metrics("node-a", {"cpu": 42}, {"cpu": 42.0}, 2000)  # newer than the primary's view
    local.touch_node("node-b", 3000.0)  # older than the primary's view: ignored
    local.open_outage("hub:hub-a", 1500.0)
    local.add_agent_outages("node-a", [(1100.0, 1200.0, "up")])

    dest = tmp_path / "serving.db"
    info = prepare_serving(primary.snapshot(), tmp_path / "local.db", dest)
    assert info["nodes"] == 2 and info["schema"] == SCHEMA_VERSION
    served = Database(dest.with_name("serving.db.part"))
    nodes = {n.name: n for n in served.list_nodes()}
    assert nodes["node-a"].metrics == {"cpu": 42} and nodes["node-a"].last_seen > 1000
    assert nodes["node-b"].last_seen == 5000.0
    assert served.get_setting("layout")["groups"] == ["from primary"]
    assert served.node_for_key(NODE_KEY) == "node-a"  # agents can still authenticate
    assert {ts for ts, _ in served.series("node-a", 0, 10)["cpu"]} == {990, 2000}
    outages = {(o["node"], o["source"]) for o in served.list_outages()}
    assert outages == {("hub:hub-a", "hub"), ("node-a", "agent")}

    # Merging the same local data twice doesn't duplicate outages.
    served.close()
    prepare_serving(primary.snapshot(), tmp_path / "local.db", dest)
    assert len(Database(dest.with_name("serving.db.part")).list_outages()) == 2


def test_prepare_serving_rejects_bad_copies(tmp_path):
    with pytest.raises(ReplicaError, match="not a database"):
        prepare_serving(gzip.compress(b"x" * 4096), tmp_path / "local.db", tmp_path / "serving.db")
    newer = Database(tmp_path / "newer.db")
    newer.set_meta("schema_version", str(SCHEMA_VERSION + 1))
    with pytest.raises(ReplicaError, match="newer Ops"):
        prepare_serving(newer.snapshot(), tmp_path / "local.db", tmp_path / "serving.db")
    assert not (tmp_path / "serving.db.part").exists()


def test_standby_sync_replaces_its_database(make_state, tmp_path, monkeypatch):
    primary = Database(tmp_path / "primary.db")
    primary.add_node("node-a", NODE_KEY)
    primary.set_setting("theme", "console")
    standby = make_state(role="standby", hub_name="hub-b")
    standby.db.set_setting("theme", "stale")

    calls = []

    def fake_fetch(url, fp, key, interval, hub_name):
        calls.append((key, interval, hub_name))
        return primary.snapshot(), {"x-ops-hub-name": "hub-a", "x-ops-term": "1"}

    key_file = tmp_path / "peer_key"
    key_file.write_text(PEER_KEY + "\n")
    object.__setattr__(standby.settings, "peer_key_file", key_file)
    monkeypatch.setattr(replication, "fetch_replica", fake_fetch)

    standby.replicator.sync_once()
    assert calls == [(PEER_KEY, 60, "hub-b")]
    assert standby.db.get_setting("theme") == "console"
    assert standby.db.node_for_key(NODE_KEY) == "node-a"
    status = standby.replicator.status()
    assert status["name"] == "hub-a" and status["reachable"] and status["error"] is None

    # Agents reporting to the standby land in both databases; the next copy
    # keeps their data.
    agent = TestClient(create_apps(standby)[1])
    with agent.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {NODE_KEY}"}) as ws:
        assert ws.receive_json()["role"] == "standby"
        ws.send_json({"type": "metrics", "cpu": 55.5, "temps": [], "fans": [], "disks": []})
        ws.send_json({"type": "heartbeat"})
    assert standby.local.get_node("node-a").metrics["cpu"] == 55.5
    standby.replicator.sync_once()
    assert standby.db.get_node("node-a").metrics["cpu"] == 55.5


def test_dashboard_shows_peer_status(state, admin, make_state):
    state.db.add_peer("standby", PEER_KEY)
    state.db.touch_peer("standby", {"hub_name": "hub-b", "interval": 60}, when=time.time() - 3600)
    hub = admin.get("/api/v1/dashboard").json()["hub"]
    assert hub["standbys"][0]["name"] == "hub-b" and hub["standbys"][0]["online"] is False
    assert "standbys" not in admin.get("/api/v1/hub").json()  # public: no peer details
    alerts = admin.get("/api/v1/dashboard").json()["alerts"]
    assert {"kind": "standby_offline", "severity": "warning"}.items() <= alerts[0].items()


def test_primary_watches_its_standby(state, ntfy_server):  # noqa: F811
    object.__setattr__(state.settings, "ntfy_url", ntfy_server)
    object.__setattr__(state.settings, "ntfy_topic", "ops-alerts")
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


def test_standby_alerts_when_the_primary_is_unreachable(make_state, ntfy_server):  # noqa: F811
    standby = make_state(role="standby", ntfy_url=ntfy_server, ntfy_topic="ops-alerts")
    rep = standby.replicator
    now = time.time()
    rep.primary_name, rep.last_ok, rep.error = "hub-a", now - 600, "can't reach the primary: Connection refused"
    monitor = Monitor(standby, started_at=now - 1000)
    asyncio.run(monitor.tick(now))
    assert "hub:hub-a" in standby.local.open_outages() and "hub:hub-a" in standby.db.open_outages()
    rep.last_ok = now + 5
    asyncio.run(monitor.tick(now + 10))
    assert standby.local.open_outages() == {} and standby.db.open_outages() == {}
    titles = [r["headers"]["Title"] for r in _FakeNtfy.received]
    assert titles == ["Primary hub hub-a is unreachable", "Primary hub hub-a is back"]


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
                self.send_header("Content-Type", "application/gzip")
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


def test_fetch_pins_the_fingerprint_before_sending_the_key(tmp_path):
    server = _TLSServer(tmp_path, b"gzip-bytes")
    try:
        with pytest.raises(ReplicaError, match="does not match"):
            fetch_replica(server.url, "sha256:" + "0" * 64, PEER_KEY, 60, "hub-b")
        assert server.requests == []  # the key never left
        body, headers = fetch_replica(server.url, server.fingerprint, PEER_KEY, 60, "hub-b")
        assert body == b"gzip-bytes" and headers["x-ops-hub-name"] == "hub-a"
        assert server.requests[0]["Authorization"] == f"Bearer {PEER_KEY}"
        assert server.requests[0]["X-Ops-Replica-Interval"] == "60"
    finally:
        server.close()
    with pytest.raises(ReplicaError, match="can't reach"):
        fetch_replica(server.url, server.fingerprint, PEER_KEY, 60, "hub-b")
