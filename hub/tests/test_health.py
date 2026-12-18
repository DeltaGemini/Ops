# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phase 2: metrics history, charts, outages and alerts."""

from __future__ import annotations

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ops_hub import metrics as history
from ops_hub.agents import record_agent_outages
from ops_hub.db import Database
from ops_hub.models import OutageReport
from ops_hub.monitor import Monitor, duration
from ops_hub.ntfy import Notifier

KEY = "opsn_test-key"


def _metrics(temp=48.0, fan=1200.0, duty=55.0, **extra):
    return {
        "type": "metrics",
        "sources": ["glances", "http:Case fan"],
        "cpu": 12.5,
        "mem_percent": 40.0,
        "mem_total": 4_000_000_000,
        "mem_used": 1_600_000_000,
        "temps": [
            {"label": "nvme", "value": 39.0, "unit": "C"},
            {"label": "cpu_thermal 0", "value": temp, "unit": "C"},
        ],
        "fans": [
            {"label": "fan1", "value": fan, "unit": "rpm"},
            {"label": "Case fan", "value": duty, "unit": "%", "max": 100},
        ],
        "disks": [{"mount": "/", "device": "/dev/sda1", "fs_type": "ext4", "total": 100, "used": 40, "percent": 40}],
        **extra,
    }


def test_metrics_message_stored(state, agent_client, admin):
    state.db.add_node("node-a", KEY)
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.receive_json()
        ws.send_json(_metrics())
        ws.send_json(_metrics(cpu=float("nan")))  # invalid JSON number: ignored, not stored
        ws.send_json({"type": "heartbeat"})
    node = admin.get("/api/v1/dashboard").json()["nodes"][0]
    assert node["metrics"]["cpu"] == 12.5
    assert node["temp"] == {"label": "cpu_thermal 0", "value": 48.0, "max": 100.0, "max_source": "default"}
    chart = admin.get("/api/v1/nodes/node-a/metrics").json()
    assert chart["window"] == "2h"
    assert chart["temp"]["label"] == "cpu_thermal 0" and len(chart["temp"]["points"]) == 1
    fans = {f["label"]: f for f in chart["fans"]}
    assert fans["Case fan"]["max"] == 100 and fans["Case fan"]["max_source"] == "source"
    assert fans["fan1"]["max"] == 1200 and fans["fan1"]["max_source"] == "highest_seen"
    assert chart["sensors"] == ["nvme", "cpu_thermal 0"]


def test_arm_default_temperature_max(state):
    state.db.add_node("node-a", KEY)
    state.db.set_snapshot("node-a", {"host": {"arch": "arm64"}, "containers": []})
    history.record(state.db, "node-a", _metrics())
    node = state.db.get_node("node-a")
    assert history.temp_max(node, history.primary_temp(node)) == (85.0, "default")
    # A Pi reports its 110 °C shutdown point; the scale stays at the throttle point.
    assert history.temp_max(node, {"label": "cpu_thermal 0", "value": 42, "max": 110}) == (85.0, "default")
    assert history.temp_max(node, {"label": "soc", "value": 42, "max": 80}) == (80.0, "sensor")
    state.db.set_snapshot("node-a", {"host": {"arch": "amd64"}, "containers": []})
    node = state.db.get_node("node-a")
    assert history.temp_max(node, {"label": "Package id 0", "value": 42, "max": 105}) == (105.0, "sensor")


def test_node_prefs_patch(state, admin):
    state.db.add_node("node-a", KEY, "192.0.2.10")
    history.record(state.db, "node-a", _metrics())
    r = admin.patch("/api/v1/nodes/node-a", json={"temp_max": 80, "temp_sensor": "nvme", "fan_max": {"fan1": 3000}})
    assert r.status_code == 200, r.text
    node = state.db.get_node("node-a")
    assert node.address == "192.0.2.10"  # untouched: not sent
    chart = admin.get("/api/v1/nodes/node-a/metrics").json()
    assert chart["temp"]["label"] == "nvme" and chart["temp"]["max"] == 80 and chart["temp"]["max_source"] == "set"
    assert next(f for f in chart["fans"] if f["label"] == "fan1")["max"] == 3000
    admin.patch("/api/v1/nodes/node-a", json={"temp_max": None, "fan_max": {"fan1": None}})
    assert state.db.get_node("node-a").prefs == {"temp_sensor": "nvme", "fan_max": {}}
    assert admin.patch("/api/v1/nodes/node-a", json={"temp_max": 500}).status_code == 422
    assert admin.patch("/api/v1/nodes/missing", json={"temp_max": 80}).status_code == 404


def test_switched_off_sensors_and_fans(state, admin, ntfy_server):
    from ops_hub.ntfy import Notifier

    state.notifier = Notifier(ntfy_server, "ops-alerts", None)
    state.db.add_node("node-a", KEY)
    history.record(state.db, "node-a", _metrics(temp=99))
    r = admin.patch(
        "/api/v1/nodes/node-a",
        json={"hidden_temps": ["cpu_thermal 0", "cpu_thermal 0"], "hidden_fans": ["fan1"]},
    )
    assert r.status_code == 200, r.text
    assert state.db.get_node("node-a").prefs == {"hidden_temps": ["cpu_thermal 0"], "hidden_fans": ["fan1"]}

    chart = admin.get("/api/v1/nodes/node-a/metrics").json()
    assert chart["temp"]["label"] == "nvme"  # the hot CPU sensor is off: next one is used
    assert [f["label"] for f in chart["fans"]] == ["Case fan"]
    # Chart settings still list everything, so a sensor can be switched back on.
    assert chart["sensors"] == ["nvme", "cpu_thermal 0"]
    assert [f["label"] for f in chart["all_fans"]] == ["fan1", "Case fan"]
    node = next(n for n in admin.get("/api/v1/dashboard").json()["nodes"] if n["name"] == "node-a")
    assert node["temp"]["label"] == "nvme"

    # A switched-off sensor raises no alert.
    asyncio.run(Monitor(state, started_at=time.time()).check_temperatures())
    assert _FakeNtfy.received == []

    # All temperatures off: no temperature at all.
    admin.patch("/api/v1/nodes/node-a", json={"hidden_temps": ["nvme", "cpu_thermal 0"]})
    assert admin.get("/api/v1/nodes/node-a/metrics").json()["temp"] is None

    # [] switches everything back on.
    admin.patch("/api/v1/nodes/node-a", json={"hidden_temps": [], "hidden_fans": None})
    assert state.db.get_node("node-a").prefs == {}
    assert admin.get("/api/v1/nodes/node-a/metrics").json()["temp"]["label"] == "cpu_thermal 0"
    assert admin.patch("/api/v1/nodes/node-a", json={"hidden_fans": ["x" * 65]}).status_code == 422


def test_metrics_window_validated(state, admin):
    state.db.add_node("node-a", KEY)
    assert admin.get("/api/v1/nodes/node-a/metrics?window=1y").status_code == 422
    assert admin.get("/api/v1/nodes/missing/metrics").status_code == 404
    assert admin.get("/api/v1/nodes/node-a/metrics?window=7d").json()["step"] % history.ROLLUP_BUCKET == 0


def test_history_rollup_prune_and_gaps(tmp_path):
    db = Database(tmp_path / "ops.db")
    db.add_node("node-a", KEY)
    start = 1_800_000_000
    # 20 minutes of samples every 30 s, then a 20-minute gap, then 10 more minutes.
    times = [start + i * 30 for i in range(40)] + [start + 2400 + i * 30 for i in range(20)]
    for i, t in enumerate(times):
        history.record(db, "node-a", _metrics(temp=40 + i % 10), now=t)
    node = db.get_node("node-a")
    chart = history.chart(db, node, "2h", now=start + 3000)
    pts = chart["temp"]["points"]
    gaps = [b[0] - a[0] for a, b in zip(pts, pts[1:], strict=False)]
    assert max(gaps) > 1000, "the offline period must show as a gap"

    history.maintain(db, now=start + 3600)
    rolled = db.series("node-a", start - 1, 300, rolled=True)["temp:cpu_thermal 0"]
    assert len(rolled) == 6  # buckets with data only: 4 before the gap, 2 after
    # Rolling up again changes nothing.
    history.maintain(db, now=start + 3600)
    assert db.series("node-a", start - 1, 300, rolled=True)["temp:cpu_thermal 0"] == rolled

    history.maintain(db, now=start + history.KEEP_SAMPLES + 4000)
    assert db.series("node-a", 0, 10) == {}
    assert db.series("node-a", 0, 300, rolled=True)  # averages outlive raw samples
    history.maintain(db, now=start + history.KEEP_ROLLUPS + 4000)
    assert db.series("node-a", 0, 300, rolled=True) == {}


def test_remove_node_removes_history(state):
    state.db.add_node("node-a", KEY)
    history.record(state.db, "node-a", _metrics())
    state.db.open_outage("node-a", time.time() - 100)
    state.db.remove_node("node-a")
    assert state.db.series("node-a", 0, 10) == {} and state.db.list_outages("node-a") == []


class _FakeNtfy(BaseHTTPRequestHandler):
    received: list[dict] = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        _FakeNtfy.received.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture
def ntfy_server():
    _FakeNtfy.received = []
    srv = HTTPServer(("127.0.0.1", 0), _FakeNtfy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_outage_opened_alerted_and_closed(make_state, ntfy_server, tmp_path):
    token = tmp_path / "ntfy_token"
    token.write_text("tk_CHANGE_ME\n")
    state = make_state(ntfy_url=ntfy_server, ntfy_topic="ops-alerts", ntfy_token_file=token)
    state.db.add_node("node-a", KEY)
    state.db.add_node("node-never-seen", "opsn_other")
    t0 = time.time()
    state.db.touch_node("node-a", t0 - 300)
    monitor = Monitor(state, started_at=t0 - 1000)

    asyncio.run(monitor.tick(t0))
    open_ = state.db.open_outages()
    assert set(open_) == {"node-a"}  # a node that never connected has no outage
    assert open_["node-a"]["started_at"] == pytest.approx(t0 - 300)
    asyncio.run(monitor.tick(t0 + 10))  # still down: no second alert
    assert len(_FakeNtfy.received) == 1
    alert = _FakeNtfy.received[0]
    assert alert["path"] == "/ops-alerts"
    assert alert["headers"]["Title"] == "node-a is offline"
    assert alert["headers"]["Authorization"] == "Bearer tk_CHANGE_ME"
    assert alert["headers"]["Priority"] == "4"

    state.db.touch_node("node-a", t0 + 20)
    asyncio.run(monitor.tick(t0 + 25))
    assert state.db.open_outages() == {}
    assert _FakeNtfy.received[1]["headers"]["Title"] == "node-a is back"
    rows = state.db.list_outages("node-a")
    assert rows[0]["ended_at"] == pytest.approx(t0 + 25)


def test_no_outages_during_startup_grace(state):
    state.db.add_node("node-a", KEY)
    now = time.time()
    state.db.touch_node("node-a", now - 3600)  # the hub itself was down
    asyncio.run(Monitor(state, started_at=now - 5).tick(now))
    assert state.db.open_outages() == {}


def test_standby_records_outages_but_leaves_alerts_to_the_primary(make_state, ntfy_server):
    state = make_state(role="standby", ntfy_url=ntfy_server, ntfy_topic="ops-alerts")
    state.db.add_node("node-a", KEY)
    now = time.time()
    state.db.touch_node("node-a", now - 300)
    state.replicator.last_ok = now  # the primary is fine
    asyncio.run(Monitor(state, started_at=now - 1000).tick(now))
    assert list(state.db.open_outages()) == ["node-a"]
    assert _FakeNtfy.received == []


def test_hot_alert_once(make_state, ntfy_server):
    state = make_state(ntfy_url=ntfy_server, ntfy_topic="ops-alerts")
    state.db.add_node("node-a", KEY)
    monitor = Monitor(state, started_at=time.time())
    for temp in (97, 98, 92, 85, 99):
        history.record(state.db, "node-a", _metrics(temp=temp))
        asyncio.run(monitor.check_temperatures())
    titles = [r["headers"]["Title"] for r in _FakeNtfy.received]
    assert titles == ["node-a is running hot", "node-a is running hot"]  # re-armed after cooling below 90 %


def test_agent_outage_report(state, agent_client, admin):
    state.db.add_node("node-a", KEY)
    now = time.time()
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {KEY}"}) as ws:
        ws.receive_json()
        report = {
            "type": "outage_report",
            "outages": [
                {"start": now - 600, "end": now - 300, "local_network": "down"},
                {"start": now - 100, "end": now + 10_000, "local_network": "up"},  # in the future: dropped
            ],
        }
        ws.send_json(report)
        ws.send_json(report)  # resent after a reconnect: not duplicated
        ws.send_json({"type": "heartbeat"})
    rows = admin.get("/api/v1/outages?node=node-a").json()
    assert len(rows) == 1 and rows[0]["source"] == "agent" and rows[0]["local_network"] == "down"


def test_agent_outage_filters():
    class S:  # minimal stand-in for HubState
        def __init__(self):
            self.rows = []
            self.db = self

        def touch_node(self, name):
            pass

        def writers(self, name):
            return [self]

        def add_agent_outages(self, name, rows):
            self.rows += rows
            return len(rows)

    s = S()
    now = 2_000_000_000
    report = OutageReport.model_validate(
        {
            "type": "outage_report",
            "outages": [
                {"start": now - 50, "end": now - 100},  # backwards
                {"start": now - 40 * 86400, "end": now},  # too long
                {"start": now - 60, "end": now - 30},
            ],
        }
    )
    assert record_agent_outages(s, "node-a", report, now=now) == 1


def test_alerts_endpoint_and_dashboard(make_state, web):
    state = web.app.state.hub
    from tests.conftest import PASSWORD

    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    state.db.add_node("node-a", KEY)
    state.db.touch_node("node-a", time.time() - 3600)
    body = web.get("/api/v1/alerts").json()
    assert body["live"][0]["kind"] == "offline" and body["live"][0]["severity"] == "critical"
    assert body["ntfy"] == {"configured": False, "server": None}
    assert web.post("/api/v1/alerts/test").status_code == 409
    assert web.get("/api/v1/dashboard").json()["alerts"] == body["live"]


def test_test_alert(make_state, ntfy_server):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps
    from tests.conftest import PASSWORD

    state = make_state(ntfy_url=ntfy_server + "/", ntfy_topic="ops alerts")
    client = TestClient(create_apps(state)[0])
    client.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert client.get("/api/v1/alerts").json()["ntfy"] == {"configured": True, "server": "127.0.0.1"}
    assert client.post("/api/v1/alerts/test").status_code == 200
    assert _FakeNtfy.received[0]["path"] == "/ops%20alerts"


def test_ntfy_unreachable_is_not_fatal(caplog):
    n = Notifier("http://127.0.0.1:1", "topic", None)
    assert n.send_sync("t", "m") is False
    assert "unreachable" in caplog.text


def test_ntfy_url_validated():
    from ops_hub.config import ConfigError, Settings

    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_NTFY_URL": "ntfy.example.internal"})
    s = Settings.from_env({"OPS_NTFY_URL": "https://ntfy.example.internal/", "OPS_NTFY_TOPIC": "x"})
    assert s.ntfy_url == "https://ntfy.example.internal"


def test_duration():
    assert duration(45) == "45 s"
    assert duration(600) == "10 min"
    assert duration(3 * 3600 + 120) == "3 h 2 min"
    assert duration(3 * 86400) == "3 d 0 h"


def test_names_and_idle_fans(state, admin):
    state.db.add_node("node-a", KEY)
    history.record(state.db, "node-a", _metrics(fan=0))
    chart = admin.get("/api/v1/nodes/node-a/metrics").json()
    # fan1 has never turned: not charted, but still in Chart settings.
    assert [f["label"] for f in chart["fans"]] == ["Case fan"]
    assert [f["label"] for f in chart["all_fans"]] == ["fan1", "Case fan"]

    r = admin.patch("/api/v1/nodes/node-a", json={"names": {"disk:/": "System", "fan:fan1": " Case "}})
    assert r.status_code == 200, r.text
    assert state.db.get_node("node-a").prefs["names"] == {"disk:/": "System", "fan:fan1": "Case"}
    admin.patch("/api/v1/nodes/node-a", json={"names": {"fan:fan1": "", "disk:/": None}})
    assert "names" not in state.db.get_node("node-a").prefs
    assert admin.patch("/api/v1/nodes/node-a", json={"names": {"bogus": "x"}}).status_code == 422
    assert admin.patch("/api/v1/nodes/node-a", json={"names": {"disk:/": "x" * 41}}).status_code == 422


def test_snoozed_node_is_recorded_but_not_alerted(state, admin):
    from ops_hub.monitor import Monitor as Mon

    from .test_notify_kinds import Recorder

    state.notifier = Recorder()
    state.db.add_node("node-a", KEY)
    t0 = time.time()
    state.db.touch_node("node-a", t0 - 300)
    r = admin.put("/api/v1/nodes/node-a/snooze", json={"hours": 8})
    assert r.status_code == 200 and r.json()["snoozed_until"] > t0 + 7 * 3600
    node = admin.get("/api/v1/dashboard").json()["nodes"][0]
    assert node["snoozed_until"] == r.json()["snoozed_until"]

    monitor = Mon(state, started_at=t0 - 1000)
    asyncio.run(monitor.tick(t0))
    assert set(state.db.open_outages()) == {"node-a"}  # still recorded
    assert state.notifier.sent == []

    assert admin.put("/api/v1/nodes/node-a/snooze", json={"hours": 0}).json()["snoozed_until"] is None
    state.db.touch_node("node-a", t0 + 20)
    asyncio.run(monitor.tick(t0 + 25))
    assert state.notifier.sent == ["node-a is back"]

    assert admin.put("/api/v1/nodes/missing/snooze", json={"hours": 1}).status_code == 404
    assert admin.put("/api/v1/nodes/node-a/snooze", json={"hours": 24 * 31}).status_code == 422
