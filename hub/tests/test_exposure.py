# SPDX-License-Identifier: AGPL-3.0-or-later
"""Port scans of the nodes and the exposure findings."""

from __future__ import annotations

import time

import pytest

from ops_hub import audit, exposure
from ops_hub.config import ConfigError, Settings
from ops_hub.models import PortScanResult, Snapshot, WorkerPoll

KEY = "opsn_test-key"
LAN = "10.0.0.5"
POLL = WorkerPoll.model_validate({"version": "0.7.0", "scanner": {"name": "trivy", "version": "0.76.2"},
                                  "port_scan": True})


def _node(state, listening=(), containers=(), docker=True, net_docker=True, lan=LAN):
    if state.db.get_node("node-a") is None:
        state.db.add_node("node-a", KEY)
    snap = Snapshot.model_validate({
        "type": "snapshot", "collected_at": time.time(), "host": {"arch": "amd64"},
        "docker": {"available": docker},
        "containers": list(containers),
        "network": {"lan": [lan], "listening": [{"proto": p, "addr": a, "port": n} for p, a, n in listening],
                    "docker": net_docker},
    })
    state.db.set_snapshot("node-a", snap.model_dump(exclude={"type"}))


def _ctr(name, image, *ports):
    return {"id": name, "name": name, "image": image, "state": "running", "status": "Up", "labels": {},
            "ports": [{"ip": "0.0.0.0", "private": p, "public": p, "type": "tcp"} for p in ports]}


def _scan(open_, closed=65000, filtered=0, ok=True, address=LAN):
    return PortScanResult.model_validate({"id": "node-a", "address": address, "ok": ok, "open": open_,
                                          "closed": closed, "filtered": filtered, "seconds": 12.5,
                                          "error": None if ok else "no answer"})


def _findings(state):
    return [f for f in audit.findings(state) if f["rule"] in ("exposed_service", "firewall_bypass", "open_ports")]


def test_setting():
    assert Settings.from_env({}).port_scan
    assert not Settings.from_env({"OPS_PORT_SCAN": "off"}).port_scan
    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_PORT_SCAN": "sometimes"})


def test_only_private_ipv4():
    assert exposure.private_ipv4("10.1.2.3") and exposure.private_ipv4("192.168.0.1")
    for bad in ("192.0.2.10", "127.0.0.1", "8.8.8.8", "fd00::1", "nope"):
        assert not exposure.private_ipv4(bad)


def test_port_scans_are_handed_out_after_images(state):
    _node(state)
    old = WorkerPoll.model_validate({"scanner": {"name": "trivy", "version": "0.76.2"}})
    assert state.scans.poll("scanner", old, now=time.time())["jobs"] == []  # old worker: no port scans
    r = state.scans.poll("scanner", POLL, now=time.time())
    assert r["port_scans"] == [{"id": "node-a", "address": LAN}] and r["wait"] == 0
    assert "port_scans" not in state.scans.poll("scanner", POLL, now=time.time())  # leased
    assert state.scans.record_ports("scanner", _scan([22]))
    assert exposure.scans(state.db)["node-a"]["open"] == [22]
    assert "port_scans" not in state.scans.poll("scanner", POLL, now=time.time())  # done for today


def test_off_hands_out_nothing(make_state):
    s = make_state(port_scan=False)
    _node(s)
    assert "port_scans" not in s.scans.poll("scanner", POLL, now=time.time())


def test_unasked_results_are_refused(state):
    _node(state)
    assert not state.scans.record_ports("scanner", _scan([22], address="10.0.0.99"))
    assert not state.scans.record_ports("scanner", PortScanResult.model_validate(
        {"id": "node-b", "address": LAN, "ok": True}))


def test_risky_services_and_summary(state):
    _node(state, listening=[("tcp", "0.0.0.0", 22), ("tcp", "0.0.0.0", 111)],
          containers=[_ctr("ollama", "ollama/ollama:latest", 11434), _ctr("db", "mariadb:11", 3306),
                      _ctr("proxy", "wollomatic/socket-proxy:1", 2376)])
    state.scans.record_ports("scanner", _scan([22, 111, 2376, 3306, 11434]))
    by = {(f["rule"], f["id"].split(":")[1]): f for f in _findings(state)}
    assert by[("exposed_service", "3306")]["severity"] == "high"
    assert by[("exposed_service", "3306")]["container"] == "db"
    assert by[("exposed_service", "11434")]["severity"] == "medium"
    assert by[("exposed_service", "2376")]["severity"] == "medium"  # a socket proxy, not the raw API
    assert "socket proxy" in by[("exposed_service", "2376")]["title"]
    rpc = by[("exposed_service", "111")]
    assert rpc["severity"] == "low" and rpc["container"] == "" and rpc["key"] == "node:node-a"
    [summary] = [f for f in _findings(state) if f["rule"] == "open_ports"]
    assert summary["title"] == "5 TCP ports reachable from the network"
    assert "22 (host)" in summary["detail"] and "3306 (db)" in summary["detail"]
    assert "No firewall blocks" in summary["detail"]
    assert not any(f["rule"] == "firewall_bypass" for f in _findings(state))  # no firewall, so nothing bypasses it


def test_docker_ports_past_a_firewall(state):
    # SSH listens on every address but doesn't answer: the firewall works for
    # the host, yet the container's port answers.
    _node(state, listening=[("tcp", "0.0.0.0", 22), ("tcp", "0.0.0.0", 8080)], containers=[_ctr("web", "nginx", 8080)])
    state.scans.record_ports("scanner", _scan([8080], closed=0, filtered=65534))
    [bypass] = [f for f in _findings(state) if f["rule"] == "firewall_bypass"]
    assert bypass["severity"] == "medium" and bypass["container"] == "web" and "DOCKER-USER" in bypass["detail"]
    assert bypass["fix"].startswith("https://docs.docker.com/")


def test_unseen_docker_past_a_firewall(state):
    # Docker runs but the agent can't see it: a listener nobody claims.
    _node(state, listening=[("tcp", "0.0.0.0", 5000), ("tcp", "0.0.0.0", 22)], docker=False, net_docker=True)
    state.scans.record_ports("scanner", _scan([5000], closed=0, filtered=65534))
    [bypass] = [f for f in _findings(state) if f["rule"] == "firewall_bypass"]
    assert bypass["severity"] == "low" and "can't see its containers" in bypass["detail"]
    assert "Either the firewall allows it" in bypass["detail"]


def test_new_ports_change_the_summary_id(state):
    _node(state)
    state.scans.record_ports("scanner", _scan([22]))
    first = next(f["id"] for f in _findings(state) if f["rule"] == "open_ports")
    state.db.set_setting("port_scans", {})
    state.scans.record_ports("scanner", _scan([22, 8080]))
    second = next(f["id"] for f in _findings(state) if f["rule"] == "open_ports")
    assert first != second  # an accepted summary comes back when a port opens


def test_failed_scan_makes_no_findings(state):
    _node(state)
    state.scans.record_ports("scanner", _scan([], ok=False))
    assert _findings(state) == []
    assert exposure.status(state)[0]["error"] == "no answer"


def test_ports_endpoint(state, admin):
    from fastapi.testclient import TestClient

    from ops_hub import scans
    from ops_hub.app import create_apps

    _node(state)
    scans.add_worker(state.db, "scanner", "opsw_w")
    client = TestClient(create_apps(state)[1])
    h = {"Authorization": "Bearer opsw_w"}
    r = client.post("/worker/v1/poll", json=POLL.model_dump(), headers=h)
    assert r.json()["port_scans"][0]["address"] == LAN
    r = client.post("/worker/v1/ports", content=_scan([22]).model_dump_json(), headers=h)
    assert r.status_code == 200, r.text
    body = admin.get("/api/v1/security/findings").json()
    assert body["scanner"]["port_scans"][0]["open"] == 1
    assert any(f["rule"] == "open_ports" for f in body["items"])
