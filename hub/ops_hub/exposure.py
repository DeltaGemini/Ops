# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit, part 3: what each node exposes to its network.

Two views are compared:

- **What the node listens on**, from its agent (the host's listening
  sockets, read from /proc), plus the ports Docker publishes for each
  container.
- **What actually answers**, from the scanner worker: once a day, inside
  the scan window, it tries a TCP connection to every port of each node's
  LAN address, from another machine on the network.

A port that answers is reachable by anything on the LAN, whatever the
node's firewall rules say. When a node's firewall blocks most ports but a
port Docker publishes still answers, that's the classic gap: Docker's own
rules skip the firewall's INPUT chain (filter in DOCKER-USER instead).

Only private IPv4 addresses are ever scanned, and only the nodes' own.
Results are a setting, so a standby has them after a takeover.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time
from typing import Any

from .models import PortScanResult
from .db import serialized

SETTING = "port_scans"
RESCAN_AFTER = 20 * 3600
RETRY_AFTER = 6 * 3600
LEASE = 30 * 60
STALE_SNAPSHOT = 15 * 60  # don't scan a node whose agent hasn't reported lately
LISTED_PORTS = 40

PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
FIREWALL_DOCS = "https://docs.docker.com/engine/network/packet-filtering-firewalls/"
UNSPECIFIED = ("0.0.0.0", "::", "")

# Services that shouldn't be reachable from the whole network: what they
# are, how bad, and why. Matched by port number, so a different service on
# the same port gets the same warning; the finding says so.
_DB = ("A database reachable from the whole network: anyone who finds a weak or default password, or a flaw, gets "
       "the data. Only the apps that use it need to reach it; don't publish its port, or bind it to 127.0.0.1.")
RISKY: dict[int, tuple[str, str, str]] = {
    23: ("Telnet", "high", "Telnet sends logins unencrypted. Use SSH and switch Telnet off."),
    2375: ("the Docker API", "high", "Whoever can reach the Docker API controls Docker, and so the host."),
    2376: ("the Docker API", "high", "Whoever can reach the Docker API controls Docker, and so the host."),
    2019: ("Caddy's admin API", "high", "It changes the web server's configuration without a login."),
    3306: ("MySQL or MariaDB", "high", _DB),
    5432: ("PostgreSQL", "high", _DB),
    6379: ("Redis", "high", "Redis has no login by default. " + _DB),
    27017: ("MongoDB", "high", _DB),
    9200: ("Elasticsearch", "high", _DB),
    11211: ("Memcached", "high", "Memcached has no login, and can be abused to flood other machines."),
    5984: ("CouchDB", "medium", _DB),
    21: ("FTP", "medium", "FTP sends logins unencrypted. Use SFTP instead."),
    5900: ("VNC", "medium", "Remote desktop with a password only, often weak and unencrypted."),
    3389: ("Remote Desktop", "medium", "Remote desktop is a common target for password guessing."),
    11434: ("Ollama", "medium", "Ollama has no login: anyone on the network can use it, download models and delete "
            "them. Bind it to 127.0.0.1, or put it behind a proxy with a login."),
    8191: ("FlareSolverr", "medium", "FlareSolverr has no login: anyone on the network can drive its browser."),
    7007: ("a Dozzle agent", "medium", "A Dozzle agent streams container logs to any Dozzle that connects. It uses "
           "Dozzle's shared default certificate unless you give it your own, so any Dozzle can read your logs."),
    111: ("rpcbind", "low", "rpcbind is only needed for NFS. It tells anyone which services run, and can be abused "
          "to flood other machines; switch it off if you don't share over NFS."),
}
SOCKET_PROXIES = ("docker-socket-proxy", "socket-proxy", "dockerproxy")


def private_ipv4(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in PRIVATE)


def scans(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.get_setting(SETTING) or {}
    return raw if isinstance(raw, dict) else {}


def targets(db: Any, now: float) -> dict[str, str]:
    """node → the LAN address to scan, for nodes whose agent reports one."""
    out: dict[str, str] = {}
    for row in db.list_nodes():
        if not row.snapshot or now - float(row.snapshot_at or 0) > STALE_SNAPSHOT:
            continue
        lan = [a for a in ((row.snapshot.get("network") or {}).get("lan") or []) if private_ipv4(a)]
        if lan:
            out[row.name] = lan[0]
    return out


def is_due(entry: dict[str, Any] | None, address: str, window: tuple[int, int] | None, now: float) -> bool:
    from .scans import in_window

    if not entry or entry.get("address") != address:
        return True
    age = now - float(entry.get("scanned_at") or 0)
    if not entry.get("ok"):
        return age >= RETRY_AFTER
    return age >= RESCAN_AFTER and in_window(window, now)


def next_job(state: Any, leases: dict[str, tuple[str, float]], worker: str, now: float) -> dict[str, str] | None:
    """The next port scan for a worker, leased to it, or None."""
    if not state.settings.port_scan:
        return None
    done = scans(state.db)
    window = state.settings.scan_window
    due = [(n, a) for n, a in sorted(targets(state.db, now).items())
           if f"ports:{n}" not in leases and is_due(done.get(n), a, window, now)]
    if not due:
        return None
    # Never-scanned nodes first, then the oldest scans.
    due.sort(key=lambda t: float((done.get(t[0]) or {}).get("scanned_at") or 0))
    node, address = due[0]
    leases[f"ports:{node}"] = (worker, now + LEASE)
    return {"id": node, "address": address}


@serialized
def record(state: Any, leases: dict[str, tuple[str, float]], worker: str, result: PortScanResult,
           now: float | None = None) -> bool:
    """Store a port scan. Only scans of a node's current LAN address, or
    ones handed to this worker, are kept."""
    now = time.time() if now is None else now
    lease = leases.pop(f"ports:{result.id}", None)
    current = targets(state.db, now).get(result.id)
    if result.address != current and (lease is None or lease[0] != worker):
        return False
    if not private_ipv4(result.address):
        return False
    done = scans(state.db)
    done[result.id] = {
        "address": result.address,
        "scanned_at": now,
        "worker": worker,
        "ok": result.ok,
        "error": None if result.ok else (result.error or "the scan failed"),
        "open": sorted(set(result.open)) if result.ok else [],
        "closed": result.closed,
        "filtered": result.filtered,
        "seconds": result.seconds,
    }
    names = {row.name for row in state.db.list_nodes()}
    state.db.set_setting(SETTING, {n: e for n, e in sorted(done.items()) if n in names})
    return True


def status(state: Any) -> list[dict[str, Any]]:
    out = []
    for node, e in sorted(scans(state.db).items()):
        out.append({"node": node, "address": e.get("address"), "scanned_at": e.get("scanned_at"),
                    "ok": e.get("ok"), "error": e.get("error"), "open": len(e.get("open") or []),
                    "filtered": e.get("filtered", 0)})
    return out


# --- findings -----------------------------------------------------------------


def _owner(port: int, node: dict[str, Any], lan: str) -> tuple[str, dict[str, Any] | None]:
    """Who answers on a port: ("container", c), ("host", None) or ("unknown", None)."""
    for c in node.get("containers") or []:
        if c.get("state") != "running":
            continue
        for p in c.get("ports") or []:
            if p.get("public") == port and p.get("type", "tcp") == "tcp" and p.get("ip", "") in (*UNSPECIFIED, lan):
                return "container", c
    for s in (node.get("network") or {}).get("listening") or []:
        if s.get("proto") == "tcp" and s.get("port") == port and s.get("addr") in (*UNSPECIFIED, lan):
            return "host", None
    return "unknown", None


def _filters(node: dict[str, Any], scan: dict[str, Any], lan: str) -> bool:
    """Whether the node's firewall blocks ports: most ports gave no answer
    at all, or something listening on every address didn't answer."""
    open_ = set(scan.get("open") or [])
    if scan.get("filtered", 0) > scan.get("closed", 0):
        return True
    published = {p.get("public") for c in node.get("containers") or [] for p in c.get("ports") or []}
    for s in (node.get("network") or {}).get("listening") or []:
        if (s.get("proto") == "tcp" and s.get("addr") in (*UNSPECIFIED, lan) and s.get("port") not in open_
                and s.get("port") not in published):
            return True
    return False


def _node_finding(rule: str, severity: str, node: str, title: str, detail: str, part: str,
                  container: str = "") -> dict[str, Any]:
    return {
        "id": f"{rule}:{part}:{node}/{container}",
        "rule": rule,
        "severity": severity,
        "title": title,
        "detail": detail,
        "fix": FIREWALL_DOCS if rule == "firewall_bypass" else None,
        "node": node,
        "container": container,
        "key": f"container:{node}/{container}" if container else f"node:{node}",
    }


def node_findings(node: dict[str, Any], done: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every exposure finding for one node, from its latest port scan."""
    name = node["name"]
    scan = done.get(name)
    if not scan or not scan.get("ok"):
        return []
    lan = str(scan.get("address") or "")
    open_ = list(scan.get("open") or [])
    if not open_:
        return []
    when = time.strftime("%d %b %Y %H:%M", time.localtime(scan.get("scanned_at") or 0))
    seen_at = f"Seen from the scanner worker on {when}, connecting to {lan}."
    filters = _filters(node, scan, lan)
    docker_unseen = bool((node.get("network") or {}).get("docker")) and not (node.get("docker") or {}).get("available")
    out: list[dict[str, Any]] = []
    described = []
    for port in open_:
        kind, c = _owner(port, node, lan)
        who = c.get("name", "") if c else ""
        described.append(f"{port} ({who or ('host' if kind == 'host' else '?')})")
        image = str((c or {}).get("image") or "").lower()
        risky = RISKY.get(port)
        if c and any(p in image for p in SOCKET_PROXIES):
            risky = ("the Docker API, through a socket proxy", "medium",
                     "Check which API calls the proxy allows and from where: anything that allows POST lets every "
                     "device on the network start, stop or restart containers. Allow only the clients that use "
                     "it, or bind it to the address they connect from.")
        if risky:
            what, severity, why = risky
            by = f"the container {who}" if who else ("a program on the host" if kind == "host" else "something")
            out.append(_node_finding(
                "exposed_service", severity, name, f"Port {port} ({what}) is reachable from the network",
                f"{by[0].upper() + by[1:]} answers on port {port}, which usually means {what}. {why} {seen_at}",
                part=str(port), container=who))
        if filters and (kind == "container" or (kind != "container" and docker_unseen)):
            detail = (f"Port {port} answers although this node's firewall blocks most ports. Docker publishes "
                      "container ports with its own rules, which skip the firewall's INPUT chain, so the firewall "
                      "doesn't protect them. If that isn't what you want, bind the port to one address (for "
                      "example 127.0.0.1) or filter it in the DOCKER-USER chain. ")
            if kind != "container":
                detail = (f"Port {port} answers although this node's firewall blocks most ports. Either the "
                          "firewall allows it, or a Docker container publishes it: Docker runs on this node but "
                          "Ops can't see its containers, and Docker's rules skip the firewall's INPUT chain. If "
                          "you allowed this port, accept this finding. ")
            out.append(_node_finding("firewall_bypass", "medium" if kind == "container" else "low", name,
                                     f"Port {port} gets past the firewall", detail + seen_at,
                                     part=str(port), container=who))
    digest = hashlib.sha256(",".join(map(str, open_)).encode()).hexdigest()[:10]
    listed = ", ".join(described[:LISTED_PORTS]) + (f" and {len(described) - LISTED_PORTS} more"
                                                     if len(described) > LISTED_PORTS else "")
    out.append(_node_finding(
        "open_ports", "low", name, f"{len(open_)} TCP port{'s' if len(open_) != 1 else ''} reachable from the network",
        f"{listed}. Anything on your network can connect to these. Check that each one should be reachable, and "
        "that each service asks for a login. Accepting this hides it until the list of ports changes. "
        + ("The firewall blocks the other ports. " if filters else "No firewall blocks the other ports: they're "
           "closed only because nothing listens on them. ") + seen_at,
        part=digest))
    return out
