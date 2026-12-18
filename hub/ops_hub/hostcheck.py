# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit, part 4: host checks.

Each node's **host report** holds failed SSH logins over the last 7 days,
pending package updates (and which are security updates), whether a reboot
is needed, and whether a firewall filters incoming traffic. It comes from:

- the node's **executor**, which runs the read-only, signed `host_report`
  command as root when the hub in control asks (every 6 hours), on nodes
  whose agent is a container; or
- the **agent** itself, when it runs directly on the host (a systemd
  service): it reads what its user may, and sends a report every 6 hours.

Reports are a setting, so a standby has them after a takeover.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from typing import Any

from .db import serialized
from .models import HostReport

log = logging.getLogger("ops.hostcheck")

SETTING = "host_reports"
EVERY = 6 * 3600
RETRY = 3600
TIMEOUT = 240.0
LISTS_STALE = 7 * 86400
UPGRADE_STALE = 30 * 86400
MANY_FAILURES = 20  # failed logins in a day that make a medium finding


def reports(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.get_setting(SETTING) or {}
    return raw if isinstance(raw, dict) else {}


@serialized
def store(db: Any, node: str, report: HostReport, now: float | None = None) -> None:
    now = time.time() if now is None else now
    items = reports(db)
    items[node] = {**report.model_dump(), "received_at": now}
    names = {row.name for row in db.list_nodes()}
    db.set_setting(SETTING, {n: r for n, r in sorted(items.items()) if n in names})


class HostChecks:
    """Asks each node's executor for a host report every 6 hours (the hub
    in control only)."""

    def __init__(self, state: Any):
        self.state = state
        self.attempted: dict[str, float] = {}
        self.running: set[str] = set()
        self.tasks: set[asyncio.Task] = set()

    def due(self, now: float) -> list[str]:
        state = self.state
        if not state.writable or getattr(state, "commands", None) is None:
            return []
        done = reports(state.db)
        out = []
        for row in state.db.list_nodes():
            if row.name not in state.connections or not (row.agent_info or {}).get("executor"):
                continue
            last = float((done.get(row.name) or {}).get("collected_at") or 0)
            if now - last >= EVERY and now - self.attempted.get(row.name, 0) >= RETRY and row.name not in self.running:
                out.append(row.name)
        return out

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for node in self.due(now):
            self.attempted[node] = now
            self.running.add(node)
            task = asyncio.get_running_loop().create_task(self._one(node))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _one(self, node: str) -> None:
        from .commands import CommandError

        try:
            result = await self.state.commands.send(node, "host_report", "", timeout=TIMEOUT)
        except CommandError as exc:
            log.info("no host report from %s: %s", node, exc)
            return
        finally:
            self.running.discard(node)
        if result.get("status") != "done" or not isinstance(result.get("report"), dict):
            log.info("no host report from %s: %s", node, str(result.get("error") or result.get("status"))[:200])
            return
        try:
            report = HostReport.model_validate(result["report"])
        except ValueError as exc:
            log.warning("%s sent an invalid host report: %s", node, str(exc)[:200])
            return
        await asyncio.to_thread(store, self.state.db, node, report)


def status(db: Any) -> list[dict[str, Any]]:
    return [{"node": n, "collected_at": r.get("collected_at"), "source": r.get("source"),
             "problems": r.get("problems") or [],
             "disks": sum(1 for d in r.get("disks") or [] if not d.get("error")),
             "disks_unreadable": [d.get("device") for d in r.get("disks") or [] if d.get("error")]}
            for n, r in sorted(reports(db).items())]


# --- findings -----------------------------------------------------------------


def _public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_global


def _days(seconds: float) -> int:
    return max(1, int(seconds // 86400))


def _finding(rule: str, severity: str, node: str, title: str, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"id": f"{rule}:{node}/", "rule": rule, "severity": severity, "title": title, "detail": detail,
            "fix": fix, "node": node, "container": "", "key": f"node:{node}"}


# NVMe drives past this much of their rated write life get a finding.
WORN_PERCENT = 90


def _disk_label(d: dict[str, Any]) -> str:
    return f"{d.get('device')}" + (f" ({d['model']})" if d.get("model") else "")


def _disk_findings(name: str, disks: list[dict[str, Any]], seen: str) -> list[dict[str, Any]]:
    """SMART: failing drives (critical), drives with bad sectors or media
    errors (high) and worn-out SSDs (medium), one finding each per node."""
    failing, errors, worn = [], [], []
    for d in disks:
        if d.get("error"):
            continue
        label = _disk_label(d)
        nvme_warn = d.get("critical_warning", -1)
        if d.get("passed") is False or (nvme_warn > 0 and nvme_warn & 0b01101):
            failing.append(label)
            continue
        counts = []
        for key, what in (("reallocated", "reallocated"), ("pending", "pending"), ("uncorrectable", "uncorrectable"),
                          ("media_errors", "media errors")):
            n = d.get(key, -1)
            if n > 0:
                counts.append(f"{n} {what}" + (" sectors" if key != "media_errors" else ""))
        if counts:
            errors.append(f"{label}: {', '.join(counts)}")
        if d.get("percent_used", -1) >= WORN_PERCENT:
            worn.append(f"{label}: {d['percent_used']} % of its rated life used")
    out = []
    backup = "Copy anything you can't lose off it now and plan to replace it. "
    if failing:
        out.append(_finding("disk_failing", "critical", name,
                            f"Drive failing: {', '.join(failing)}",
                            f"SMART reports {'these drives' if len(failing) > 1 else 'this drive'} as failing. "
                            + backup + seen))
    if errors:
        out.append(_finding("disk_errors", "high", name,
                            f"Drive errors on {len(errors)} drive{'s' if len(errors) != 1 else ''}",
                            "; ".join(errors) + ". A few reallocated sectors can stay stable for years, but a "
                            "rising count or any pending or uncorrectable sectors often come before a failure. "
                            + backup + seen))
    if worn:
        out.append(_finding("disk_worn", "medium", name, "SSD nearly worn out",
                            "; ".join(worn) + ". Plan to replace it before it reaches 100 %. " + seen))
    return out


def node_findings(node: dict[str, Any], done: dict[str, dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    name = node["name"]
    r = done.get(name)
    if not r:
        return []
    when = time.strftime("%d %b %Y %H:%M", time.localtime(r.get("collected_at") or 0))
    via = "its executor" if r.get("source") == "executor" else "its agent"
    seen = f"From the host report {via} sent on {when}."
    out: list[dict[str, Any]] = []

    ssh = r.get("ssh")
    if ssh and (ssh.get("failed_7d") or ssh.get("invalid_users_7d")):
        sources = ssh.get("sources") or []
        public = [s for s in sources if _public(str(s.get("address")))]
        listed = ", ".join(f"{s['address']} ({s['count']})" for s in sources)
        f24, f7 = ssh.get("failed_24h", 0), ssh.get("failed_7d", 0)
        detail = (f"{f7} failed SSH login{'s' if f7 != 1 else ''} in 7 days ({f24} in the last 24 hours)"
                  + (f", and {ssh['invalid_users_7d']} tries with user names that don't exist" if ssh.get("invalid_users_7d") else "")
                  + (f". Busiest addresses: {listed}." if listed else "."))
        if public:
            sev, title = "high", "SSH logins tried from the internet"
            detail += (" Some came from internet addresses, so SSH is reachable from outside your network: close "
                       "the port forward, or allow key logins only (PasswordAuthentication no) and use fail2ban. ")
        elif f24 >= MANY_FAILURES:
            sev, title = "medium", "Many failed SSH logins"
            detail += (" That many from your own network is unusual: check the device at that address. ")
        else:
            sev, title = "low", "Failed SSH logins"
            detail += " From your own network: usually a mistyped password. "
        out.append(_finding("ssh_failures", sev, name, title, detail + seen,
                            "https://man.openbsd.org/sshd_config#PasswordAuthentication"))

    up = r.get("updates")
    if up:
        pending, security = up.get("pending", 0), up.get("security", 0)
        names = ", ".join((up.get("packages") or [])[:12])
        if up.get("manager") == "apt":
            lists_age = now - float(up.get("lists_at") or 0) if up.get("lists_at") else None
            if security:
                out.append(_finding(
                    "security_updates", "high", name, f"{security} security update{'s' if security != 1 else ''} waiting",
                    f"{pending} package update{'s' if pending != 1 else ''} in all, {security} of them from the security "
                    f"archive ({names}). Install them: on OpenMediaVault under System, Update Management, or with "
                    f"apt full-upgrade. {seen}"))
            elif pending:
                out.append(_finding("pending_updates", "low", name, f"{pending} package update{'s' if pending != 1 else ''} waiting",
                                    f"None of them is a security update ({names}). {seen}"))
            unread = [str(u) for u in (up.get("unread") or [])]
            if unread:
                security_unread = any("security" in u for u in unread)
                out.append(_finding(
                    "package_source_unread", "high" if security_unread else "medium", name,
                    ("Security updates can't be seen" if security_unread else
                     f"{len(unread)} package source{'s' if len(unread) != 1 else ''} not read"),
                    f"apt has no package list for: {', '.join(unread)}. apt-get update only warns when a source "
                    "fails (a missing signing key, a suite that no longer exists), so its updates stay invisible"
                    + (", and the security update count above can't be trusted" if security_unread else "")
                    + ". Run apt-get update and read its warnings (W: or E: lines) to see why. " + seen))
            if lists_age is not None and lists_age > LISTS_STALE:
                out.append(_finding(
                    "stale_package_lists", "medium", name,
                    f"Package lists not refreshed for {_days(lists_age)} days",
                    "So Ops (and you) can't see new security updates. Check that the daily apt update runs "
                    f"(apt-daily.timer) and that the node can reach its package mirrors. {seen}"))
        elif pending:
            age = now - float(up.get("upgraded_at") or 0) if up.get("upgraded_at") else None
            old = age is not None and age > UPGRADE_STALE
            out.append(_finding(
                "pending_updates", "medium" if old else "low", name,
                f"{pending} package update{'s' if pending != 1 else ''} waiting",
                (f"The last full system upgrade was {_days(age)} days ago. " if age is not None else "")
                + f"{up.get('manager')} doesn't mark security updates, so update regularly ({names}). {seen}"))

    if r.get("reboot_required"):
        out.append(_finding("reboot_required", "medium", name, "Restart needed",
                            "Updates were installed that only take effect after a restart (often the kernel or core "
                            f"libraries), so their fixes aren't active yet. {seen}"))

    fw = r.get("firewall")
    if fw and not fw.get("active") and fw.get("tool") in ("iptables", "none"):
        out.append(_finding(
            "no_firewall", "low", name, "No host firewall",
            f"Incoming traffic is accepted (INPUT policy {fw.get('input_policy') or 'ACCEPT'}), so every port "
            "something listens on is reachable from your network; the port scan shows which. On a home network "
            "behind a router this is common. A firewall wouldn't cover Docker's published ports anyway "
            f"(they skip the INPUT chain). {seen}",
            "https://docs.docker.com/engine/network/packet-filtering-firewalls/"))

    out += _disk_findings(name, r.get("disks") or [], seen)

    if r.get("problems"):
        out.append(_finding(
            "host_report_incomplete", "low", name, "Part of the host report couldn't be read",
            "; ".join(r["problems"]) + ". " + (
                "If the agent runs as a systemd service, give it SupplementaryGroups=systemd-journal to read failed "
                "logins. " if any("systemd-journal" in p for p in r["problems"]) else "") + seen))
    return out
