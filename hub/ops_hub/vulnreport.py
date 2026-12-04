# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plain-text report of the vulnerabilities the scanner worker found.

One section per scanned image (an image shared by several containers is
listed once, with every container that runs it): when and with what it
was scanned, how many vulnerabilities of each severity, and the details
Ops keeps for the critical and high ones (ID, package, installed and fixed
versions, title, link). Ops keeps only counts for medium and low ones.
Built from what the hub already stores; nothing is fetched.
"""

from __future__ import annotations

import time
from typing import Any

from . import audit, scans
from .dashboard import build_nodes
from .registry import parse_ref
from .updates import SETTING as UPDATES_SETTING
from .updates import image_key, node_arch

LEVELS = ("critical", "high", "medium", "low", "unknown")
RULE = "=" * 72


def _when(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "unknown"


def _users(state: Any) -> dict[str, list[dict[str, Any]]]:
    """digest → the containers running the image its tag points to."""
    updates = state.db.get_setting(UPDATES_SETTING) or {}
    images = updates.get("images") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    for n in build_nodes(state, with_widgets=False):
        arch = node_arch({"host": n.get("host")})
        for c in n["containers"]:
            ref = parse_ref(c.get("image", ""))
            if ref is None:
                continue
            digest = ((images.get(image_key(ref, arch)) or {}).get("ids") or {}).get("manifest")
            if digest:
                out.setdefault(digest, []).append({"node": n["name"], "container": c.get("name", ""),
                                                   "key": c.get("key"), "state": c.get("state")})
    return out


def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple:
    counts = item[1].get("counts") or {}
    return (not item[1].get("ok"), *(-(counts.get(level) or 0) for level in LEVELS), item[1].get("image") or "")


def report(state: Any, now: float | None = None) -> str:
    now = time.time() if now is None else now
    done = scans.scans(state.db)
    users = _users(state)
    accepted = {f["key"] for f in audit.findings(state) if f.get("rule") == "image_cves" and f.get("accepted")}
    hub = state.settings.hub_name

    lines = ["Ops vulnerability report", f"Hub: {hub}", f"Created: {_when(now)}", ""]
    if not done:
        lines.append("No image has been scanned yet. Image scans need the scanner worker; see the deploy guide.")
        return "\n".join(lines) + "\n"

    totals = {level: 0 for level in LEVELS}
    for entry in done.values():
        for level in LEVELS:
            totals[level] += (entry.get("counts") or {}).get(level) or 0
    failed = sum(1 for e in done.values() if not e.get("ok"))
    lines.append(f"Images scanned: {len(done) - failed}" + (f" ({failed} more could not be scanned)" if failed else ""))
    lines.append("Vulnerabilities: " + ", ".join(f"{totals[level]} {level}" for level in LEVELS))
    lines.append("Details are kept for critical and high vulnerabilities; medium and low are counted only.")
    lines.append("")

    for digest, entry in sorted(done.items(), key=_sort_key):
        lines.append(RULE)
        lines.append(f"Image: {entry.get('image') or '?'} ({entry.get('arch') or '?'})")
        lines.append(f"Digest: {digest}")
        running = users.get(digest) or []
        if running:
            for u in running:
                note = " (accepted)" if u["key"] in accepted else ""
                lines.append(f"Used by: {u['container']} on {u['node']}{note}")
        else:
            lines.append("Used by: no running container reports this image now")
        scanner = f"{entry.get('scanner') or 'scanner'} {entry.get('scanner_version') or ''}".strip()
        lines.append(f"Scanned: {_when(entry.get('scanned_at'))} with {scanner}"
                     + (f", database from {entry['db_updated_at']}" if entry.get("db_updated_at") else ""))
        if entry.get("os"):
            lines.append(f"Operating system: {entry['os']}")
        if not entry.get("ok"):
            lines.append(f"Scan failed: {entry.get('error') or 'no reason given'}")
            lines.append("")
            continue
        counts, fixable = entry.get("counts") or {}, entry.get("fixable") or {}
        lines.append("Found: " + ", ".join(
            f"{counts.get(level) or 0} {level}" + (f" ({fixable[level]} fixable)" if fixable.get(level) else "")
            for level in LEVELS))
        vulns = entry.get("vulns") or []
        serious = (counts.get("critical") or 0) + (counts.get("high") or 0)
        if vulns:
            lines.append("")
            if len(vulns) < serious:
                lines.append(f"The first {len(vulns)} of {serious} critical and high, fixable first:")
            for v in vulns:
                fix = f"fixed in {v['fixed']}" if v.get("fixed") else "no fix yet"
                lines.append(f"  {v.get('id')}  {str(v.get('severity', '')).upper()}  "
                             f"{v.get('package') or '?'} {v.get('installed') or ''} ({fix})".rstrip())
                if v.get("title"):
                    lines.append(f"      {v['title']}")
                if v.get("url"):
                    lines.append(f"      {v['url']}")
        elif not serious:
            lines.append("No critical or high vulnerabilities.")
        lines.append("")
    return "\n".join(lines) + "\n"


def filename(now: float | None = None) -> str:
    return time.strftime("ops-vulnerabilities-%Y-%m-%d.txt", time.localtime(time.time() if now is None else now))
