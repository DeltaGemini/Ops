# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit: container configuration checks, plus the image
vulnerability findings from the scanner worker (see scans.py).

Findings are worked out from what the agents already report (each
container's published ports and the security-relevant part of its
configuration), so nothing extra is fetched. The rules follow the ideas of
the CIS Docker Benchmark, written in Ops's own words, and each links to
Docker's documentation for the fix.

A finding can be **accepted**: it stays listed, stops counting towards the
Alerts badge and never alerts. An acceptance can carry a reason and an
expiry; once it expires the finding is open again. Accepted findings are a
setting, so a standby gets them with the setup.

Only running containers are checked: a stopped container's settings don't
expose anything until it starts.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .db import serialized

log = logging.getLogger("ops.audit")

ACCEPTED_SETTING = "accepted_findings"
SEEN_META = "findings_seen"
# Open findings per day, for the trend on the Alerts page.
TREND_META = "findings_trend"
TREND_DAYS = 56
SEVERITIES = ("critical", "high", "medium", "low")
# Severities that count towards the Alerts badge and send ntfy alerts.
# What the Alerts badge and notifications count. Medium and low findings
# are listed for review but don't raise the badge (changed in 0.12: medium
# findings, such as containers without limits, were too noisy).
ALERTING = ("critical", "high")

DOCS = "https://docs.docker.com"
COMPOSE = f"{DOCS}/reference/compose-file/services/"
LINKS = {
    "privileged": f"{COMPOSE}#privileged",
    "docker_socket": f"{DOCS}/engine/security/protect-access/",
    "cap_add": f"{COMPOSE}#cap_add",
    "host_network": f"{COMPOSE}#network_mode",
    "host_pid": f"{COMPOSE}#pid",
    "host_ipc": f"{COMPOSE}#ipc",
    "unconfined": f"{DOCS}/engine/security/seccomp/",
    "host_mount": f"{COMPOSE}#volumes",
    "root_user": f"{COMPOSE}#user",
    "all_interfaces": f"{DOCS}/engine/network/packet-filtering-firewalls/",
    "no_limits": f"{DOCS}/engine/containers/resource_constraints/",
}

DANGEROUS_CAPS = {"ALL": "high", "SYS_ADMIN": "high", "SYS_MODULE": "high", "SYS_PTRACE": "medium",
                  "SYS_RAWIO": "medium", "NET_ADMIN": "medium", "DAC_READ_SEARCH": "medium"}
# Host paths a container shouldn't be able to write (or, for "/", read).
SENSITIVE_PATHS = ("/etc", "/proc", "/sys", "/boot", "/dev", "/root", "/var/lib/docker", "/run", "/var/run", "/usr",
                   "/bin", "/sbin", "/lib")
SOCKET_PROXIES = ("docker-socket-proxy", "socket-proxy", "dockerproxy")


def _finding(rule: str, severity: str, node: str, c: dict[str, Any], title: str, detail: str,
             part: str = "") -> dict[str, Any]:
    name = c.get("name", "")
    return {
        "id": f"{rule}{':' + part if part else ''}:{node}/{name}",
        "rule": rule,
        "severity": severity,
        "title": title,
        "detail": detail,
        "fix": LINKS.get(rule),
        "node": node,
        "container": name,
        "key": f"container:{node}/{name}",
    }


def _image_name(c: dict[str, Any]) -> str:
    return str(c.get("image") or "").split("@", 1)[0].lower()


def _is_root(user: str) -> bool:
    who = user.split(":", 1)[0].strip()
    return who in ("", "0", "root")


def check_container(node: str, c: dict[str, Any]) -> list[dict[str, Any]]:
    """Every finding for one container."""
    if c.get("state") != "running":
        return []
    out: list[dict[str, Any]] = []
    image = _image_name(c)
    cfg = c.get("config") or None

    published = [p for p in c.get("ports") or [] if p.get("public") and p.get("ip", "") in ("", "0.0.0.0", "::")]
    if published and not (cfg and cfg.get("network_mode") == "host"):
        ports = ", ".join(f"{p['public']}/{p.get('type', 'tcp')}" for p in published[:12])
        out.append(_finding(
            "all_interfaces", "low", node, c, "Ports published on every network interface",
            f"{ports}. Docker opens published ports with its own firewall rules, which skip the host firewall's "
            "INPUT chain, so a host firewall doesn't protect them. Bind them to one address (for example "
            "127.0.0.1:8080:80, or the LAN address) or filter them in the DOCKER-USER chain.",
        ))

    if cfg is None:
        return out

    if cfg.get("privileged"):
        out.append(_finding("privileged", "high", node, c, "Runs privileged",
                            "A privileged container has every capability and the host's devices: escaping it to "
                            "the host is easy. Give it only the capabilities or devices it needs instead."))

    for m in cfg.get("mounts") or []:
        src = str(m.get("source") or "")
        if src.endswith("docker.sock"):
            proxy = any(p in image for p in SOCKET_PROXIES)
            out.append(_finding(
                "docker_socket", "medium" if proxy else "high", node, c, "Docker socket mounted",
                ("This is a socket proxy, which needs the socket; make sure it allows only the API calls its "
                 "clients need, and that it isn't published on the network.") if proxy else
                ("Whoever controls this container controls Docker, and so the host; mounting the socket read-only "
                 "doesn't change that. Use a socket proxy that allows only what the app needs, or accept this "
                 "if you trust the app."),
                part=str(m.get("destination") or ""),
            ))
            continue
        if m.get("type") != "bind":
            continue
        rw = bool(m.get("rw"))
        if src == "/":
            out.append(_finding("host_mount", "high" if rw else "medium", node, c,
                                f"The host's whole filesystem is mounted{' writable' if rw else ''}",
                                f"/ is mounted at {m.get('destination')}. Mount only the folders it needs.",
                                part="/"))
        elif rw and any(src == p or src.startswith(p + "/") for p in SENSITIVE_PATHS):
            out.append(_finding("host_mount", "medium", node, c, f"System folder {src} mounted writable",
                                f"{src} is mounted at {m.get('destination')} and can be changed from the container. "
                                "Mount it read-only if the app only reads it.", part=src))

    for cap in cfg.get("cap_add") or []:
        name = str(cap).upper().removeprefix("CAP_")
        sev = DANGEROUS_CAPS.get(name)
        if sev:
            out.append(_finding("cap_add", sev, node, c, f"Extra capability {name}",
                                f"The container was given {name}, which lets it do things normally reserved for the "
                                "host's administrator. Remove it unless the app really needs it.", part=name))

    if cfg.get("network_mode") == "host":
        out.append(_finding("host_network", "medium", node, c, "Uses the host's network",
                            "It shares the host's network stack: every port it opens is open on the host, and it "
                            "can see all the host's network traffic. Use a bridge network with published ports "
                            "unless it needs the host network (for example for discovery)."))
    if cfg.get("pid_mode") == "host":
        out.append(_finding("host_pid", "high", node, c, "Shares the host's processes",
                            "It can see, and with enough rights signal, every process on the host."))
    if cfg.get("ipc_mode") == "host":
        out.append(_finding("host_ipc", "medium", node, c, "Shares the host's IPC namespace",
                            "It can reach the host's shared memory."))
    unconfined = [o for o in cfg.get("security_opt") or [] if "unconfined" in str(o)]
    if unconfined:
        out.append(_finding("unconfined", "medium", node, c, "Security profile switched off",
                            f"{', '.join(unconfined)}: the kernel's restrictions on what the container can do are "
                            "off. Remove this unless the app needs it."))

    if _is_root(str(cfg.get("user") or "")):
        note = (" This image starts as root and switches to the user in PUID/PGID by itself; if those are set, "
                "accept this finding.") if "linuxserver" in image else ""
        out.append(_finding("root_user", "low", node, c, "Runs as root",
                            "The app runs as root inside the container, so a flaw in it gets root's rights there "
                            "(and on the host, if it escapes). Run it as another user if the image supports that."
                            + note))
    if not cfg.get("memory") and not cfg.get("nano_cpus") and not cfg.get("cpu_quota"):
        out.append(_finding("no_limits", "low", node, c, "No memory or CPU limit",
                            "A runaway or attacked container can use all of the host's memory and CPU. Set a "
                            "memory limit at least."))
    return out


def findings(state: Any, nodes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every current finding, accepted ones included, worst first."""
    if nodes is None:
        from .dashboard import build_nodes  # dashboard imports this module

        nodes = build_nodes(state, with_widgets=False)
    from . import exposure, hostcheck, scans
    from .updates import SETTING as UPDATES_SETTING
    from .updates import node_arch

    accepted = accepted_findings(state.db, time.time())
    seen = _seen(state.db)
    updates = state.db.get_setting(UPDATES_SETTING) or {}
    done = scans.scans(state.db)
    out: list[dict[str, Any]] = []
    ports = exposure.scans(state.db)
    hosts = hostcheck.reports(state.db)
    for n in nodes:
        arch = node_arch({"host": n.get("host")})
        node_items = exposure.node_findings(n, ports) if ports else []
        if hosts:
            node_items.extend(hostcheck.node_findings(n, hosts))
        for c in n["containers"]:
            items = check_container(n["name"], c)
            cves = scans.container_finding(n["name"], arch, c, updates, done) if done else None
            if cves:
                items.append(cves)
            node_items.extend(items)
        for f in node_items:
            _mark(f, accepted.get(f["id"]))
            f["first_seen"] = seen.get(f["id"])
            f["node_online"] = n["online"]
            out.append(f)
    from . import tailscale, webtls

    for f in [*tailscale.findings(state.db), *webtls.findings(state.settings)]:
        _mark(f, accepted.get(f["id"]))
        f["first_seen"] = seen.get(f["id"])
        f["node_online"] = True
        out.append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    out.sort(key=lambda f: (f["accepted"], order[f["severity"]], f["node"], f["container"], f["id"]))
    return out


def dashboard_summary(items: list[dict[str, Any]], top: int = 12) -> dict[str, Any]:
    """The summary plus the worst open findings, for the Security widget."""
    worst = [f for f in items if not f["accepted"] and f["severity"] in ALERTING][:top]
    return {
        **summary(items),
        "top": [{k: f[k] for k in ("id", "severity", "title", "node", "container")} for f in worst],
    }


def summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    open_ = [f for f in items if not f["accepted"]]
    by = {s: sum(1 for f in open_ if f["severity"] == s) for s in SEVERITIES}
    return {
        "open": len(open_),
        "accepted": len(items) - len(open_),
        "by_severity": by,
        # What the Alerts badge counts.
        "alerting": sum(by[s] for s in ALERTING),
    }


def _mark(f: dict[str, Any], a: dict[str, Any] | None) -> None:
    f["accepted"] = a is not None
    f["accepted_at"] = (a or {}).get("at")
    f["accepted_reason"] = (a or {}).get("reason")
    f["accepted_until"] = (a or {}).get("until")


def accepted_findings(db: Any, now: float | None = None) -> dict[str, dict[str, Any]]:
    """Accepted findings by id. With `now`, acceptances that have expired
    are left out."""
    raw = db.get_setting(ACCEPTED_SETTING) or {}
    if not isinstance(raw, dict):
        return {}
    if now is None:
        return raw
    return {k: v for k, v in raw.items() if not _expired(v, now)}


def _expired(a: Any, now: float) -> bool:
    until = a.get("until") if isinstance(a, dict) else None
    return isinstance(until, (int, float)) and until <= now


def set_accepted(db: Any, finding_id: str, accepted: bool, now: float | None = None, *,
                 reason: str | None = None, days: int | None = None) -> None:
    set_accepted_many(db, [finding_id], accepted, now, reason=reason, days=days)


@serialized
def set_accepted_many(db: Any, finding_ids: list[str], accepted: bool, now: float | None = None, *,
                      reason: str | None = None, days: int | None = None) -> None:
    """Accept findings (with an optional reason, and for `days` if given),
    or undo that. Expired acceptances are dropped on the way."""
    at = time.time() if now is None else now
    items = accepted_findings(db, at)
    for finding_id in finding_ids:
        if accepted:
            entry: dict[str, Any] = {"at": at}
            if reason and reason.strip():
                entry["reason"] = reason.strip()
            if days:
                entry["until"] = at + days * 86400
            items[finding_id] = entry
        else:
            items.pop(finding_id, None)
    db.set_setting(ACCEPTED_SETTING, dict(sorted(items.items())))


def _seen(db: Any) -> dict[str, float]:
    try:
        data = json.loads(db.get_meta(SEEN_META) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def new_findings(state: Any, now: float | None = None) -> list[dict[str, Any]]:
    """Record when each finding was first seen, and return the open,
    alerting ones that are new since the last call. The first call only
    records (so an upgrade doesn't alert about everything at once)."""
    now = time.time() if now is None else now
    db = state.db
    first_run = db.get_meta(SEEN_META) is None
    seen = _seen(db)
    current = findings(state)
    fresh = [f for f in current if f["id"] not in seen]
    ids = {f["id"] for f in current}
    for f in fresh:
        seen[f["id"]] = now
    # Forget findings that are gone, so they alert again if they come back.
    seen = {k: v for k, v in seen.items() if k in ids}
    db.set_meta(SEEN_META, json.dumps(seen, separators=(",", ":")))
    _record_trend(db, current, now)
    if first_run:
        return []
    return [f for f in fresh if not f["accepted"] and f["severity"] in ALERTING]


def _record_trend(db: Any, current: list[dict[str, Any]], now: float) -> None:
    """Keep today's open and alerting counts (the latest check of the day)."""
    open_ = [f for f in current if not f["accepted"]]
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    days = trend(db)
    days = [d for d in days if d["day"] != day]
    days.append({"day": day, "open": len(open_), "alerting": sum(1 for f in open_ if f["severity"] in ALERTING)})
    db.set_meta(TREND_META, json.dumps(days[-TREND_DAYS:], separators=(",", ":")))


def trend(db: Any) -> list[dict[str, Any]]:
    """Open findings per day, oldest first, for up to TREND_DAYS days."""
    try:
        data = json.loads(db.get_meta(TREND_META) or "[]")
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return sorted((d for d in data if isinstance(d, dict) and isinstance(d.get("day"), str)), key=lambda d: d["day"])
