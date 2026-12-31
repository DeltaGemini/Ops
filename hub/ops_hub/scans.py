# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit, part 2: image vulnerability scans by the scanner worker.

The worker is a separate container (on the node with the most memory to
spare) that runs a pinned vulnerability scanner. It connects out to the
hubs' agent endpoint with its own worker key, asks the hub in control for
an image to scan, scans it straight from its registry and sends back a
compact result. It opens no port and never touches Docker.

What gets scanned comes from the update checker: for every image and node
architecture in use, the platform image its tag points to now. Scans are
kept by that image's digest, so an image shared by several containers is
scanned once. An image never scanned is scanned at any time; a rescan
(new vulnerabilities are published every day) happens at most once a day,
inside the scan window (`OPS_SCAN_WINDOW`, 01-06 hub local time by default).

When a tag moves on, the image a container still runs keeps being scanned
(by digest), so the new image can be compared with it before an automatic
update (see safety.py).

Worker registrations and results are settings, so the standby has them
with the setup and can carry on after a takeover.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from typing import Any

from . import exposure
from .db import serialized
from .models import PortScanResult, ScanResult, WorkerPoll
from .registry import is_version, parse_ref
from .updates import SETTING as UPDATES_SETTING
from .updates import image_key

log = logging.getLogger("ops.scans")

WORKERS_SETTING = "workers"
SCANS_SETTING = "image_scans"
RESCAN_AFTER = 20 * 3600  # "daily", with room for the window to drift
RETRY_AFTER = 6 * 3600
LEASE = 130 * 60  # longer than the longest scan timeout; unreported scans are then handed out again
IDLE_WAIT = 300  # seconds a worker waits before asking again when nothing is due
MAX_VULNS = 50  # critical and high vulnerabilities kept per image
FINDING_CVES = 20  # of those, listed in each finding
MAX_PACKAGES = 60  # packages summed up per image
# Scanner releases that must never be used (compromised builds, CVE-2026-33634).
BANNED = {"trivy": {"0.69.4", "0.69.5", "0.69.6"}}
SEVERITY_ORDER = ("critical", "high", "medium", "low", "unknown")


# --- worker registrations -----------------------------------------------------


def new_worker_key() -> str:
    return "opsw_" + secrets.token_urlsafe(32)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def workers(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.get_setting(WORKERS_SETTING) or {}
    return raw if isinstance(raw, dict) else {}


@serialized
def add_worker(db: Any, name: str, key: str, now: float | None = None) -> bool:
    items = workers(db)
    if name in items:
        return False
    items[name] = {"key_hash": _hash(key), "created_at": time.time() if now is None else now}
    db.set_setting(WORKERS_SETTING, dict(sorted(items.items())))
    return True


@serialized
def set_worker_key(db: Any, name: str, key: str) -> bool:
    items = workers(db)
    if name not in items:
        return False
    items[name]["key_hash"] = _hash(key)
    db.set_setting(WORKERS_SETTING, items)
    return True


@serialized
def remove_worker(db: Any, name: str) -> bool:
    items = workers(db)
    if items.pop(name, None) is None:
        return False
    db.set_setting(WORKERS_SETTING, items)
    return True


def worker_for_key(db: Any, key: str) -> str | None:
    want = _hash(key)
    for name, w in workers(db).items():
        if secrets.compare_digest(str(w.get("key_hash", "")), want):
            return name
    return None


# --- what to scan -------------------------------------------------------------


def targets(db: Any) -> dict[str, dict[str, Any]]:
    """digest → what the worker needs to scan it, for every image in use
    whose registry the update checker could read."""
    images = (db.get_setting(UPDATES_SETTING) or {}).get("images") or {}
    out: dict[str, dict[str, Any]] = {}
    for entry in images.values():
        digest = (entry.get("ids") or {}).get("manifest")
        if not digest or entry.get("error"):
            continue
        out.setdefault(digest, {
            "digest": digest,
            "ref": f"{entry['registry']}/{entry['repository']}@{digest}",
            "platform": f"linux/{entry.get('arch') or 'amd64'}",
            "image": entry.get("image") or entry["repository"],
            "arch": entry.get("arch") or "amd64",
        })
    return out


def _image_ids(db: Any) -> dict[str, list[str]]:
    """digest → every ID a node can know that image by."""
    images = (db.get_setting(UPDATES_SETTING) or {}).get("images") or {}
    out: dict[str, set[str]] = {}
    for entry in images.values():
        ids = entry.get("ids") or {}
        if ids.get("manifest") and not entry.get("error"):
            out.setdefault(ids["manifest"], set()).update(
                v for v in [*ids.values(), *(entry.get("variants") or [])] if v)
    return {d: sorted(v) for d, v in out.items()}


def outrun(db: Any, done: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Like targets(), for images scanned earlier that a container still
    runs although the tag has moved on."""
    done = scans(db) if done is None else done
    current = targets(db)
    running = {c.get("image_id") for n in db.list_nodes() for c in (n.snapshot or {}).get("containers") or []}
    return {
        d: {"digest": d, "ref": e["ref"], "platform": f"linux/{e.get('arch') or 'amd64'}",
            "image": e.get("image") or "", "arch": e.get("arch") or "amd64"}
        for d, e in done.items()
        if d not in current and e.get("ref") and running.intersection(e.get("image_ids") or [])
    }


@serialized
def remember_ids(db: Any) -> None:
    """Note on each scan of a current image the IDs and reference it is
    known by, while the update check still has them."""
    done, current, known = scans(db), targets(db), _image_ids(db)
    changed = False
    for d, e in done.items():
        if d in current:
            ids = sorted({*(e.get("image_ids") or []), *known.get(d, [])})
            if e.get("ref") != current[d]["ref"] or e.get("image_ids") != ids:
                e.update(ref=current[d]["ref"], image_ids=ids)
                changed = True
    if changed:
        db.set_setting(SCANS_SETTING, done)


def scans(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.get_setting(SCANS_SETTING) or {}
    return raw if isinstance(raw, dict) else {}


def in_window(window: tuple[int, int] | None, now: float) -> bool:
    if window is None:
        return True
    start, end = window
    hour = time.localtime(now).tm_hour
    return start <= hour < end if start < end else hour >= start or hour < end


def is_due(entry: dict[str, Any] | None, window: tuple[int, int] | None, now: float) -> bool:
    if not entry:
        return True
    age = now - max(float(entry.get("scanned_at") or 0), float(entry.get("tried_at") or 0))
    if not entry.get("ok"):
        return age >= RETRY_AFTER
    return age >= RESCAN_AFTER and in_window(window, now)


def banned(scanner: str, version: str) -> bool:
    return version.lstrip("v") in BANNED.get(scanner.lower(), set())


class Scans:
    """Hands out scan jobs and records results. Leases are kept in memory:
    after a restart a job in progress is simply handed out again."""

    def __init__(self, state: Any):
        self.state = state
        self.leases: dict[str, tuple[str, float]] = {}
        # worker name → what it last said about itself (live, not copied)
        self.seen: dict[str, dict[str, Any]] = {}

    def _due(self, now: float) -> list[dict[str, Any]]:
        db = self.state.db
        done = scans(db)
        window = self.state.settings.scan_window
        wanted = {**targets(db), **outrun(db, done)}
        due = [t for d, t in wanted.items() if is_due(done.get(d), window, now)]
        # Never-scanned images first, then the oldest scans.
        due.sort(key=lambda t: (done.get(t["digest"]) is not None, (done.get(t["digest"]) or {}).get("scanned_at", 0)))
        return due

    def poll(self, worker: str, info: WorkerPoll, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        self.seen[worker] = {"at": now, "version": info.version, "scanner": info.scanner.name,
                             "scanner_version": info.scanner.version, "db_updated_at": info.scanner.db_updated_at}
        if banned(info.scanner.name, info.scanner.version):
            log.error("worker %s runs %s %s, a compromised release; not handing it any work",
                      worker, info.scanner.name, info.scanner.version)
            return {"jobs": [], "wait": IDLE_WAIT, "refused": "This scanner release must not be used; replace it."}
        remember_ids(self.state.db)
        self.leases = {d: lease for d, lease in self.leases.items() if lease[1] > now}
        due = [t for t in self._due(now) if t["digest"] not in self.leases]
        if not due:
            ports = exposure.next_job(self.state, self.leases, worker, now) if info.port_scan else None
            if ports:
                return {"jobs": [], "port_scans": [ports], "wait": 0}
            return {"jobs": [], "wait": IDLE_WAIT}
        job = due[0]
        self.leases[job["digest"]] = (worker, now + LEASE)
        return {"jobs": [{k: job[k] for k in ("digest", "ref", "platform", "image")}], "wait": 0}

    def record_ports(self, worker: str, result: PortScanResult, now: float | None = None) -> bool:
        return exposure.record(self.state, self.leases, worker, result, now)

    @serialized
    def record(self, worker: str, result: ScanResult, now: float | None = None) -> bool:
        """Store one result. Only results for an image handed to this
        worker, or still in use, are kept."""
        now = time.time() if now is None else now
        db = self.state.db
        done = scans(db)
        wanted = {**targets(db), **outrun(db, done)}
        lease = self.leases.pop(result.digest, None)
        if result.digest not in wanted and (lease is None or lease[0] != worker):
            return False
        target = wanted.get(result.digest) or {}
        entry: dict[str, Any] = {
            "image": target.get("image", ""),
            "arch": target.get("arch", ""),
            "scanned_at": now,
            "worker": worker,
            "ok": result.ok,
            "error": None if result.ok else (result.error or "the scan failed"),
            "scanner": result.scanner.name,
            "scanner_version": result.scanner.version,
            "db_updated_at": result.scanner.db_updated_at,
            "os": result.os,
            "counts": result.counts.model_dump(),
            "fixable": result.fixable.model_dump(),
            "kernel": result.kernel.model_dump(),
            "checked": result.checked,
            "vulns": [],
            "ref": target.get("ref"),
            "image_ids": _image_ids(db).get(result.digest) or (done.get(result.digest) or {}).get("image_ids") or [],
        }
        if banned(result.scanner.name, result.scanner.version):
            entry.update(ok=False, error=f"{result.scanner.name} {result.scanner.version} is a compromised release; "
                                         "the result was thrown away", counts={}, fixable={})
        elif result.ok:
            # Workers before 0.21 list a vulnerability once per package and
            # include kernel packages; merge and drop those here too.
            merged = merge_vulns([v.model_dump() for v in result.vulns])
            entry["vulns"] = merged[:MAX_VULNS]
            entry["ids_by_severity"] = {s: [v["id"] for v in merged if v["severity"] == s] for s in ("critical", "high")}
            if result.packages is not None:
                entry["packages"] = [p.model_dump() for p in result.packages][:MAX_PACKAGES]
        kept = done.get(result.digest)
        if not entry["ok"] and kept and kept.get("ok") and result.digest not in targets(db):
            # An older image may be gone from its registry: its last good
            # scan is still what the new image is compared with.
            entry = {**kept, "tried_at": now}
        done[result.digest] = entry
        # Forget images that are no longer in use.
        done = {d: e for d, e in done.items() if d in wanted}
        db.set_setting(SCANS_SETTING, done)
        return True

    def status(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        db = self.state.db
        done = scans(db)
        wanted = targets(db)
        registered = workers(db)
        return {
            "workers": [{"name": name, "last_seen": (self.seen.get(name) or {}).get("at"),
                         **{k: v for k, v in (self.seen.get(name) or {}).items() if k != "at"}} for name in sorted(registered)],
            "images": len(wanted),
            "scanned": sum(1 for d in wanted if (done.get(d) or {}).get("ok")),
            "failed": sum(1 for d in wanted if d in done and not done[d].get("ok")),
            "due": len(self._due(now)),
            "window": list(self.state.settings.scan_window) if self.state.settings.scan_window else None,
            "port_scan": self.state.settings.port_scan,
            "port_scans": exposure.status(self.state),
        }


# --- findings -----------------------------------------------------------------


KERNEL_PACKAGES = {"linux-libc-dev", "linux-headers", "linux-api-headers", "linux-source", "kernel", "kernel-headers",
                   "kernel-devel", "kernel-core", "kernel-modules"}
KERNEL_PREFIXES = ("linux-headers-", "linux-image-", "linux-modules-", "linux-kbuild-", "linux-source-",
                   "linux-tools-", "linux-cloud-tools-", "kernel-headers-", "kernel-devel-")


def is_kernel_package(name: str) -> bool:
    """Kernel headers and kernels: a container runs on the host's kernel,
    so vulnerabilities in these aren't in what it runs."""
    n = name.strip().lower()
    return n in KERNEL_PACKAGES or n.startswith(KERNEL_PREFIXES)


def _join(values: list[str]) -> str:
    out: list[str] = []
    for value in values:
        for part in str(value or "").split(", "):
            if part and part not in out:
                out.append(part)
    return ", ".join(out)


def merge_vulns(vulns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per vulnerability ID, its packages (and their versions)
    comma-separated, at its worst severity; kernel packages left out.
    Only critical and high are kept, fixable first within each severity."""
    by_id: dict[str, dict[str, Any]] = {}
    parts: dict[str, dict[str, list[str]]] = {}
    for v in vulns:
        if v.get("severity") not in ("critical", "high"):
            continue
        packages = [p for p in str(v.get("package") or "").split(", ") if p]
        if packages and all(is_kernel_package(p) for p in packages):
            continue
        vid = str(v.get("id") or "")
        m = by_id.get(vid)
        if m is None:
            by_id[vid] = m = dict(v)
            parts[vid] = {"package": [], "installed": [], "fixed": []}
        elif SEVERITY_ORDER.index(v["severity"]) < SEVERITY_ORDER.index(m["severity"]):
            m["severity"] = v["severity"]
        for k in ("title", "url"):
            m[k] = m.get(k) or v.get(k) or ""
        parts[vid]["package"] += [p for p in packages if not is_kernel_package(p)]
        parts[vid]["installed"].append(v.get("installed") or "")
        parts[vid]["fixed"].append(v.get("fixed") or "")
    out = []
    for vid, m in by_id.items():
        m["package"] = _join(parts[vid]["package"])[:200]
        m["installed"] = _join(parts[vid]["installed"])[:120]
        m["fixed"] = _join(parts[vid]["fixed"])[:200]
        out.append(m)
    out.sort(key=lambda v: (SEVERITY_ORDER.index(v["severity"]), not v.get("fixed"), v.get("id") or ""))
    return out


def _version_key(v: str) -> tuple:
    return tuple((0, int(t)) if t.isdigit() else (1, t) for t in re.findall(r"\d+|[A-Za-z]+", v))


def highest_version(fixed: str) -> str:
    """The highest of comma-separated fixed versions: the one that fixes
    them all. A plain number-by-number comparison, good enough to show."""
    versions = [v for v in str(fixed or "").split(", ") if v]
    return max(versions, key=_version_key) if versions else ""


def package_summary(scan: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Critical and high vulnerabilities per package (or group of packages
    found together), most affected first, each with the version that fixes
    them all. Uses the worker's summary over every vulnerability when there
    is one; otherwise sums up the listed ones and says it's partial if
    those aren't all of them."""
    out: list[dict[str, Any]]
    if scan.get("packages") is not None:
        out = [dict(p) for p in scan["packages"]]
        partial = False
    else:
        by_name: dict[str, dict[str, Any]] = {}
        vulns = scan.get("vulns") or []
        for v in vulns:
            name = v.get("package") or ""
            if not name or v.get("severity") not in ("critical", "high"):
                continue
            p = by_name.setdefault(name, {"name": name, "installed": v.get("installed") or "", "fixed": "",
                                          "critical": 0, "high": 0, "fixable": 0})
            p[v["severity"]] += 1
            if v.get("fixed"):
                p["fixable"] += 1
                p["fixed"] = _join([p["fixed"], v["fixed"]])
        out = sorted(by_name.values(), key=lambda p: (-p["critical"], -p["high"], p["name"]))
        counts = scan.get("counts") or {}
        partial = len(vulns) < (counts.get("critical") or 0) + (counts.get("high") or 0)
    for p in out:
        p["fixed"] = highest_version(p.get("fixed") or "")
    return out[:MAX_PACKAGES], partial


def pinned(image: str, update: dict[str, Any] | None) -> dict[str, Any] | None:
    """Whether a container's image reference stays on one release: pinned
    by digest, or a version tag. Pulling again won't bring fixes to these,
    so the update checker only notices when a newer tag exists. Returns how
    it's pinned and the newer tags known, or None for a moving tag."""
    ref = parse_ref(image)
    if ref is None:
        return None
    if not ref.digest and not is_version(ref.tag):
        return None
    update = update or {}
    return {"by": "digest" if ref.digest else "tag", "image": image.split("@", 1)[0] if ref.digest else ref.name,
            "newer": list(update.get("newer") or []), "major": list(update.get("major") or [])}


def pinned_advice(pin: dict[str, Any]) -> str:
    how = "pinned by digest" if pin["by"] == "digest" else f"pinned to the version tag {pin['image'].rsplit(':', 1)[-1]}"
    if pin["newer"]:
        return f"Its image is {how}, so it won't get these fixes until you move to a newer tag ({', '.join(pin['newer'])})."
    if pin["major"]:
        return (f"Its image is {how}, so it won't get these fixes until you move to a newer tag; only a new major "
                f"version is out ({', '.join(pin['major'])}), which may need upgrade steps.")
    return (f"Its image is {how}, so pulling again won't bring these fixes, and no newer tag of the same shape has "
            "been found: check whether the maintainer publishes a rebuilt image under another tag.")


def _severity(counts: dict[str, int], fixable: dict[str, int]) -> str | None:
    """Only critical and high vulnerabilities make a finding. A critical one
    with a fix available is critical; unfixable ones rank one lower,
    because there's nothing to do yet but watch."""
    if fixable.get("critical"):
        return "critical"
    if counts.get("critical") or fixable.get("high"):
        return "high"
    if counts.get("high"):
        return "medium"
    return None


def container_finding(node: str, arch: str, c: dict[str, Any], updates: dict[str, Any],
                      done: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    from .audit import _finding  # audit imports this module

    if c.get("state") != "running":
        return None
    ref = parse_ref(c.get("image", ""))
    if ref is None:
        return None
    entry = (updates.get("images") or {}).get(image_key(ref, arch)) or {}
    ids = entry.get("ids") or {}
    digest = ids.get("manifest")
    scan = done.get(digest or "")
    if not scan or not scan.get("ok"):
        return None
    counts, fixable = scan.get("counts") or {}, scan.get("fixable") or {}
    severity = _severity(counts, fixable)
    if severity is None:
        return None
    parts = [f"{counts[s]} {s}" for s in ("critical", "high") if counts.get(s)]
    fixes = (fixable.get("critical") or 0) + (fixable.get("high") or 0)
    total = (counts.get("critical") or 0) + (counts.get("high") or 0)
    when = time.strftime("%d %b %Y", time.localtime(scan.get("scanned_at") or 0))
    detail = (f"{fixes} of {total} have a fixed version upstream: a newer image that includes it fixes them, so "
              "update the image, or ask its maintainer for one. " if fixes else
              "None of them has a fix yet; watch for an image update. ")
    running = c.get("image_id") or ref.digest or ""
    if running and running not in {v for v in ids.values() if v} | set(entry.get("variants") or []):
        detail += ("This container runs an older image than its tag now points to, and the scan is of the newer "
                   "one: update the container first. ")
    pin = pinned(c.get("image", ""), entry) if fixable.get("critical") else None
    if pin:
        detail += pinned_advice(pin) + " "
    detail += (f"Scanned {when} with {scan.get('scanner') or 'the scanner'} {scan.get('scanner_version') or ''}"
               .rstrip() + (f" ({scan['os']})." if scan.get("os") else "."))
    f = _finding("image_cves", severity, node, c, f"Known vulnerabilities in its image: {', '.join(parts)}",
                 detail, part=digest.removeprefix("sha256:")[:12])
    f["cves"] = merge_vulns(scan.get("vulns") or [])[:FINDING_CVES]
    f["cve_total"] = total
    f["packages"], f["packages_partial"] = package_summary(scan)
    if pin:
        f["pinned"] = pin["by"]
    return f
