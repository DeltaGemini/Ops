# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit: container configuration checks and accepting findings."""

from __future__ import annotations

import asyncio
import time

from ops_hub import audit
from ops_hub.models import Snapshot
from ops_hub.monitor import Monitor

KEY = "opsn_test-key"


def _c(name="app", image="example/app:1", state="running", ports=None, **cfg):
    base = {"privileged": False, "user": "1000", "network_mode": "bridge", "pid_mode": "", "ipc_mode": "private",
            "cap_add": [], "security_opt": [], "memory": 512 * 1024 * 1024, "nano_cpus": 0, "cpu_quota": 0,
            "mounts": []}
    base.update(cfg)
    return {"id": name, "name": name, "image": image, "state": state, "status": "Up", "labels": {},
            "ports": ports or [], "config": base}


def _rules(c):
    return sorted(f["rule"] for f in audit.check_container("node-a", c))


def test_a_tidy_container_has_no_findings():
    assert _rules(_c()) == []


def test_stopped_containers_are_not_checked():
    assert _rules(_c(state="exited", privileged=True)) == []


def test_each_rule():
    assert _rules(_c(privileged=True)) == ["privileged"]
    assert _rules(_c(user="")) == ["root_user"]
    assert _rules(_c(user="0:0")) == ["root_user"]
    assert _rules(_c(memory=0)) == ["no_limits"]
    assert _rules(_c(memory=0, nano_cpus=500_000_000)) == []
    assert _rules(_c(network_mode="host")) == ["host_network"]
    assert _rules(_c(pid_mode="host")) == ["host_pid"]
    assert _rules(_c(ipc_mode="host")) == ["host_ipc"]
    assert _rules(_c(security_opt=["seccomp=unconfined"])) == ["unconfined"]
    assert _rules(_c(cap_add=["CAP_NET_ADMIN", "CHOWN"])) == ["cap_add"]


def test_ports_on_every_interface():
    ports = [{"ip": "0.0.0.0", "private": 80, "public": 8080, "type": "tcp"},
             {"ip": "127.0.0.1", "private": 81, "public": 8081, "type": "tcp"},
             {"ip": "", "private": 82, "type": "tcp"}]  # not published
    [f] = audit.check_container("node-a", _c(ports=ports))
    assert f["rule"] == "all_interfaces" and "8080/tcp" in f["detail"] and "8081" not in f["detail"]
    assert "DOCKER-USER" in f["detail"] and f["severity"] == "low"


def test_docker_socket():
    sock = [{"type": "bind", "source": "/var/run/docker.sock", "destination": "/var/run/docker.sock", "rw": False}]
    [f] = audit.check_container("node-a", _c(mounts=sock))
    assert f["rule"] == "docker_socket" and f["severity"] == "high" and "read-only" in f["detail"]
    [f] = audit.check_container("node-a", _c(image="tecnativa/docker-socket-proxy:v0.5", mounts=sock))
    assert f["severity"] == "medium"


def test_host_mounts():
    def m(src, rw):
        return [{"type": "bind", "source": src, "destination": "/x", "rw": rw}]

    assert [f["severity"] for f in audit.check_container("n", _c(mounts=m("/", True)))] == ["high"]
    assert [f["severity"] for f in audit.check_container("n", _c(mounts=m("/", False)))] == ["medium"]
    assert _rules(_c(mounts=m("/etc/app", True))) == ["host_mount"]
    assert _rules(_c(mounts=m("/etc/app", False))) == []
    assert _rules(_c(mounts=m("/srv/data", True))) == []
    assert _rules(_c(mounts=[{"type": "volume", "source": "/var/lib/docker/volumes/x/_data",
                              "destination": "/d", "rw": True}])) == []


def test_old_agents_without_config_get_port_checks_only():
    c = _c(ports=[{"ip": "0.0.0.0", "private": 80, "public": 80, "type": "tcp"}])
    c["config"] = None
    assert _rules(c) == ["all_interfaces"]


def test_linuxserver_root_note():
    [f] = audit.check_container("n", _c(image="lscr.io/linuxserver/sonarr:latest", user=""))
    assert "PUID" in f["detail"]


def test_snapshot_model_keeps_config_and_never_env():
    snap = Snapshot.model_validate({"type": "snapshot", "containers": [
        {"id": "1", "name": "a", "image": "x", "config": {"privileged": True, "env": ["P=secret"],
                                                         "mounts": [{"type": "bind", "source": "/", "destination": "/h"}]}}
    ]}).model_dump()
    cfg = snap["containers"][0]["config"]
    assert cfg["privileged"] and cfg["mounts"][0]["source"] == "/" and "env" not in cfg


def _node(state, containers):
    state.db.add_node("node-a", KEY)
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "containers": containers})


def test_api_lists_and_accepts(state, admin):
    _node(state, [_c(privileged=True, user="")])
    r = admin.get("/api/v1/security/findings").json()
    assert [f["rule"] for f in r["items"]] == ["privileged", "root_user"]
    assert r["summary"] == {"open": 2, "accepted": 0, "by_severity": {"critical": 0, "high": 1, "medium": 0, "low": 1},
                            "alerting": 1}
    fid = r["items"][0]["id"]
    assert admin.put("/api/v1/security/accept", json={"id": fid}).status_code == 200
    r = admin.get("/api/v1/security/findings").json()
    assert r["items"][-1]["id"] == fid and r["items"][-1]["accepted"] and r["summary"]["alerting"] == 0
    assert admin.get("/api/v1/dashboard").json()["security"]["accepted"] == 1
    assert admin.put("/api/v1/security/accept", json={"id": fid, "accepted": False}).status_code == 200
    assert admin.get("/api/v1/security/findings").json()["summary"]["accepted"] == 0
    assert admin.put("/api/v1/security/accept", json={"id": "nope:node-a/x"}).status_code == 404


def test_standby_cannot_accept(make_state):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps

    from .conftest import PASSWORD

    standby = make_state(role="standby")
    web = TestClient(create_apps(standby)[0])
    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert web.put("/api/v1/security/accept", json={"id": "x"}).status_code == 409


def test_new_findings_alert_once_and_not_on_first_run(state, monkeypatch):
    sent = []

    class Notifier:
        configured = True

        async def send(self, title, message, priority="default", tags=None, kind=None):
            sent.append((title, message, priority))

    monkeypatch.setattr(state, "notifier", Notifier())
    _node(state, [_c(privileged=True)])
    mon = Monitor(state)
    asyncio.run(mon.check_findings(time.time()))
    assert sent == []  # the first run only records what's there
    snap = state.db.get_node("node-a").snapshot
    snap["containers"].append(_c(name="web", pid_mode="host", user=""))
    state.db.set_snapshot("node-a", snap)
    asyncio.run(mon.check_findings(time.time()))
    assert len(sent) == 1 and sent[0][0] == "1 new security finding" and "web on node-a" in sent[0][1]
    assert sent[0][2] == "high"  # root_user is low, so only host_pid alerts
    asyncio.run(mon.check_findings(time.time()))
    assert len(sent) == 1


def test_accepted_findings_travel_with_the_setup(state, tmp_path):
    from ops_hub.db import Database

    audit.set_accepted(state.db, "privileged:node-a/app", True)
    other = Database(tmp_path / "other.db")
    other.import_setup(state.db.export_setup())
    assert "privileged:node-a/app" in audit.accepted_findings(other)
    other.close()


def test_accept_many_and_medium_does_not_alert(state, admin):
    _node(state, [_c(privileged=True, user=""), {**_c(user=""), "name": "web", "id": "bbb"}])
    r = admin.get("/api/v1/security/findings").json()
    roots = [f["id"] for f in r["items"] if f["rule"] == "root_user"]
    assert len(roots) == 2
    got = admin.put("/api/v1/security/accept-many", json={"ids": roots + ["gone:node-a/x"]}).json()
    assert got["ids"] == roots
    r = admin.get("/api/v1/security/findings").json()
    assert sorted(f["id"] for f in r["items"] if f["accepted"]) == sorted(roots)
    assert admin.put("/api/v1/security/accept-many", json={"ids": roots, "accepted": False}).status_code == 200
    assert admin.get("/api/v1/security/findings").json()["summary"]["accepted"] == 0
    assert admin.put("/api/v1/security/accept-many", json={"ids": []}).status_code == 422


def test_accept_with_reason_and_expiry(state, admin):
    _node(state, [_c(privileged=True, user="")])
    fid = admin.get("/api/v1/security/findings").json()["items"][0]["id"]
    t0 = time.time()
    r = admin.put("/api/v1/security/accept", json={"id": fid, "reason": "  needs the GPU  ", "days": 30})
    assert r.status_code == 200
    f = next(f for f in admin.get("/api/v1/security/findings").json()["items"] if f["id"] == fid)
    assert f["accepted"] and f["accepted_reason"] == "needs the GPU"
    assert t0 + 30 * 86400 - 5 < f["accepted_until"] < t0 + 30 * 86400 + 5
    # Once it expires, the finding is open again and counts in the badge.
    items = audit.accepted_findings(state.db)
    items[fid]["until"] = t0 - 1
    state.db.set_setting(audit.ACCEPTED_SETTING, items)
    r = admin.get("/api/v1/security/findings").json()
    assert not next(f for f in r["items"] if f["id"] == fid)["accepted"] and r["summary"]["alerting"] == 1
    # The next write drops the expired entry.
    audit.set_accepted(state.db, "other:node-a/x", True)
    assert fid not in audit.accepted_findings(state.db)
    assert admin.put("/api/v1/security/accept", json={"id": fid, "days": 0}).status_code == 422
    assert admin.put("/api/v1/security/accept", json={"id": fid, "reason": "x" * 301}).status_code == 422


def test_accept_many_with_reason(state, admin):
    _node(state, [_c(user=""), {**_c(user=""), "name": "web", "id": "bbb"}])
    roots = [f["id"] for f in admin.get("/api/v1/security/findings").json()["items"]]
    admin.put("/api/v1/security/accept-many", json={"ids": roots, "reason": "vendor images", "days": 90})
    items = admin.get("/api/v1/security/findings").json()["items"]
    assert {f["accepted_reason"] for f in items} == {"vendor images"} and all(f["accepted_until"] for f in items)


def test_trend_keeps_one_entry_per_day(state):
    _node(state, [_c(privileged=True, user="")])
    day = 86400
    t0 = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    audit.new_findings(state, t0)
    audit.new_findings(state, t0 + 60)
    audit.new_findings(state, t0 + day)
    got = audit.trend(state.db)
    assert [d["day"] for d in got] == ["2026-12-01", "2026-12-02"]
    assert got[-1] == {"day": "2026-12-02", "open": 2, "alerting": 1}
    for i in range(2, 70):
        audit.new_findings(state, t0 + i * day)
    assert len(audit.trend(state.db)) == audit.TREND_DAYS
