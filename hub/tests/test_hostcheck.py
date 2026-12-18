# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host reports and the host findings."""

from __future__ import annotations

import asyncio
import time

from ops_hub import audit, hostcheck
from ops_hub.models import HostReport, HostReportMessage

KEY = "opsn_test-key"
NOW = 1_800_000_000.0


def _report(**kw):
    base = {"collected_at": NOW, "source": "executor", "problems": []}
    base.update(kw)
    return HostReport.model_validate(base)


def _host_findings(state, now=NOW):
    rules = ("ssh_failures", "security_updates", "pending_updates", "stale_package_lists", "reboot_required",
             "no_firewall", "host_report_incomplete", "package_source_unread")
    nodes = [{"name": "node-a", "online": True, "containers": []}]
    return {f["rule"]: f for f in hostcheck.node_findings(nodes[0], hostcheck.reports(state.db), now=now)
            if f["rule"] in rules}


def test_apt_node(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(
        ssh={"failed_24h": 1, "failed_7d": 3, "invalid_users_7d": 1,
             "sources": [{"address": "10.0.0.9", "count": 3}]},
        updates={"manager": "apt", "pending": 69, "security": 3, "packages": ["libssl3t64", "openssh-server"],
                 "lists_at": NOW - 3600},
        firewall={"tool": "iptables", "active": False, "input_policy": "ACCEPT", "docker_user": 0},
        reboot_required=True))
    f = _host_findings(state)
    assert f["ssh_failures"]["severity"] == "low" and "10.0.0.9 (3)" in f["ssh_failures"]["detail"]
    assert f["security_updates"]["severity"] == "high" and "libssl3t64" in f["security_updates"]["detail"]
    assert f["reboot_required"]["severity"] == "medium"
    assert f["no_firewall"]["severity"] == "low" and f["no_firewall"]["key"] == "node:node-a"
    assert "stale_package_lists" not in f and "pending_updates" not in f


def test_attempts_from_the_internet_and_stale_lists(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(
        ssh={"failed_24h": 2, "failed_7d": 2, "sources": [{"address": "203.0.113.7", "count": 2}]},
        updates={"manager": "apt", "pending": 2, "security": 0, "packages": ["tzdata"], "lists_at": NOW - 9 * 86400}))
    f = _host_findings(state)
    # 203.0.113.0/24 is documentation space, not global; a real internet
    # address makes this high.
    assert f["ssh_failures"]["severity"] == "low"
    hostcheck.store(state.db, "node-a", _report(
        ssh={"failed_24h": 2, "failed_7d": 2, "sources": [{"address": "8.8.8.8", "count": 2}]}))
    assert _host_findings(state)["ssh_failures"]["severity"] == "high"
    hostcheck.store(state.db, "node-a", _report(
        updates={"manager": "apt", "pending": 2, "security": 0, "packages": ["tzdata"], "lists_at": NOW - 9 * 86400}))
    f = _host_findings(state)
    assert f["pending_updates"]["severity"] == "low" and f["stale_package_lists"]["title"].startswith(
        "Package lists not refreshed for 9 days")


def test_unread_sources(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(
        updates={"manager": "apt", "pending": 0, "security": 0, "lists_at": NOW - 3600,
                 "unread": ["http://security.debian.org/debian-security trixie-security"]}))
    f = _host_findings(state)["package_source_unread"]
    assert f["severity"] == "high" and f["title"] == "Security updates can't be seen"
    assert "trixie-security" in f["detail"] and "can't be trusted" in f["detail"]
    hostcheck.store(state.db, "node-a", _report(
        updates={"manager": "apt", "lists_at": NOW - 3600,
                 "unread": ["https://example.internal/debian stable", "https://example.internal/extras stable"]}))
    f = _host_findings(state)["package_source_unread"]
    assert f["severity"] == "medium" and f["title"] == "2 package sources not read"


def test_arch_agent_report(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(
        source="agent",
        updates={"manager": "pacman", "pending": 250, "packages": ["linux"], "upgraded_at": NOW - 40 * 86400},
        firewall={"tool": "ufw", "active": True, "input_policy": "DROP"},
        problems=["failed logins: couldn't read the journal (the agent's user needs the systemd-journal group)"]))
    f = _host_findings(state)
    assert f["pending_updates"]["severity"] == "medium" and "40 days ago" in f["pending_updates"]["detail"]
    assert "no_firewall" not in f
    assert "SupplementaryGroups=systemd-journal" in f["host_report_incomplete"]["detail"]
    assert "its agent" in f["pending_updates"]["detail"]


def test_findings_appear_in_the_audit(state):
    state.db.add_node("node-a", KEY)
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "host": {}, "containers": []})
    hostcheck.store(state.db, "node-a", _report(reboot_required=True))
    assert any(f["rule"] == "reboot_required" for f in audit.findings(state))


def test_agent_message_validates():
    msg = HostReportMessage.model_validate({"type": "host_report", "report": {"collected_at": 1, "problems": None}})
    assert msg.report.problems == []


class FakeBus:
    def __init__(self, result):
        self.result, self.sent = result, []

    async def send(self, node, command, container, action=None, timeout=0):
        self.sent.append((node, command, container))
        return self.result


def test_the_hub_asks_executors_every_six_hours(state):
    state.db.add_node("node-a", KEY)
    state.db.set_agent_info("node-a", {"executor": True})
    state.db.add_node("node-b", "opsn_other")  # no executor: its agent reports by itself
    state.connections["node-a"] = object()
    state.connections["node-b"] = object()
    state.commands = FakeBus({"status": "done", "report": {"collected_at": NOW, "source": "executor",
                                                          "reboot_required": True}})
    checks = hostcheck.HostChecks(state)
    assert checks.due(NOW) == ["node-a"]

    async def run():
        checks.tick(NOW)
        await asyncio.gather(*checks.tasks)

    asyncio.run(run())
    assert state.commands.sent == [("node-a", "host_report", "")]
    assert hostcheck.reports(state.db)["node-a"]["reboot_required"]
    assert checks.due(NOW + 3600) == []  # fresh
    assert checks.due(NOW + hostcheck.EVERY + 1) == ["node-a"]


def test_a_standby_asks_nothing(make_state):
    standby = make_state(role="standby")
    standby.db.add_node("node-a", KEY)
    standby.db.set_agent_info("node-a", {"executor": True})
    standby.connections["node-a"] = object()
    assert hostcheck.HostChecks(standby).due(NOW) == []


def _disk_findings(state):
    return {f["rule"]: f for f in hostcheck.node_findings({"name": "node-a"}, hostcheck.reports(state.db), now=NOW)
            if f["rule"].startswith("disk_")}


def test_disk_health_findings(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(disks=[
        {"device": "/dev/sda", "type": "sat", "model": "Example Disk", "passed": True, "reallocated": 0,
         "pending": 0, "uncorrectable": 0},
        {"device": "/dev/sdb", "type": "sat", "model": "Old Disk", "passed": True, "reallocated": 8, "pending": 2},
        {"device": "/dev/nvme0", "type": "nvme", "passed": True, "percent_used": 95, "media_errors": 0,
         "critical_warning": 0},
        {"device": "/dev/sdc", "type": "sat", "error": "couldn't read SMART"},
    ]))
    f = _disk_findings(state)
    assert set(f) == {"disk_errors", "disk_worn"}
    assert f["disk_errors"]["severity"] == "high" and "/dev/sdb (Old Disk): 8 reallocated sectors, 2 pending" \
        in f["disk_errors"]["detail"]
    assert f["disk_worn"]["severity"] == "medium" and "95 %" in f["disk_worn"]["detail"]
    status = hostcheck.status(state.db)[0]
    assert status["disks"] == 3 and status["disks_unreadable"] == ["/dev/sdc"]


def test_failing_drive_is_critical(state):
    state.db.add_node("node-a", KEY)
    hostcheck.store(state.db, "node-a", _report(disks=[
        {"device": "/dev/sda", "model": "Bad Disk", "passed": False, "reallocated": 300},
        {"device": "/dev/nvme0", "passed": True, "critical_warning": 4},  # reliability degraded
        {"device": "/dev/nvme1", "passed": True, "critical_warning": 2},  # only too warm: not failing
    ]))
    f = _disk_findings(state)
    assert f["disk_failing"]["severity"] == "critical"
    assert "/dev/sda (Bad Disk)" in f["disk_failing"]["title"] and "/dev/nvme0" in f["disk_failing"]["title"]
    assert "nvme1" not in f["disk_failing"]["title"]
