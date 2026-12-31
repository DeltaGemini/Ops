# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plain-text report of the vulnerabilities the scanner worker found.

It starts with one line per container that has critical or high
vulnerabilities, worst first, with the packages most of them are in.
Then one section per scanned image (an image shared by several containers is
listed once, with every container that runs it): when and with what it
was scanned, what the scanner found to check, how many vulnerabilities of
each severity, and the details Ops keeps for the critical and high ones
(ID, packages, installed and fixed versions, title, link), one line per
vulnerability, after a summary per package. Ops keeps only counts for
medium and low ones.

Images are sorted by what can be fixed: fixable critical, then fixable
high, then the rest. Vulnerabilities only in kernel packages are counted
apart and left out of the totals: a container runs on the host's kernel.
An image where the scanner found nothing it could check is "unverified",
not clean. Images pinned to one release (by digest or a version tag) that
have fixable critical vulnerabilities are listed first, because the
update checker can't flag them: pulling again brings no fix.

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
    """digest → the containers running the image its tag points to, with
    how each one's image reference is pinned (None for a moving tag)."""
    updates = state.db.get_setting(UPDATES_SETTING) or {}
    images = updates.get("images") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    for n in build_nodes(state, with_widgets=False):
        arch = node_arch({"host": n.get("host")})
        for c in n["containers"]:
            ref = parse_ref(c.get("image", ""))
            if ref is None:
                continue
            entry = images.get(image_key(ref, arch)) or {}
            digest = (entry.get("ids") or {}).get("manifest")
            if digest:
                out.setdefault(digest, []).append({"node": n["name"], "container": c.get("name", ""),
                                                   "key": c.get("key"), "state": c.get("state"),
                                                   "pinned": scans.pinned(c.get("image", ""), entry)})
    return out


def unverified(entry: dict[str, Any]) -> str | None:
    """Why a successful scan with no operating system proves nothing, or
    None when the scanner did find something to check."""
    if not entry.get("ok") or entry.get("os"):
        return None
    checked = entry.get("checked")
    if checked is None:
        return ("No operating system was detected, and this scan came from a worker older than 0.21, which "
                "doesn't say what else it checked. Zero findings may only mean there was nothing to check.")
    if not checked:
        return ("The scanner found no operating system packages and no application packages it could check, "
                "so zero findings proves nothing. A minimal image, or packages installed in a way the scanner "
                "can't read.")
    return None


def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple:
    e = item[1]
    counts, fixable = e.get("counts") or {}, e.get("fixable") or {}
    return (not e.get("ok"), -(fixable.get("critical") or 0), -(fixable.get("high") or 0),
            -(counts.get("critical") or 0), -(counts.get("high") or 0), e.get("image") or "")


def _counts(counts: dict[str, int], fixable: dict[str, int] | None = None) -> str:
    fixable = fixable or {}
    return ", ".join(f"{counts.get(level) or 0} {level}" + (f" ({fixable[level]} fixable)" if fixable.get(level) else "")
                     for level in LEVELS)


def _package_line(p: dict[str, Any]) -> str:
    parts = [f"{p[level]} {level}" for level in ("critical", "high") if p.get(level)]
    fix = f"{p['fixable']} fixable, fixed in {p['fixed']}" if p.get("fixable") and p.get("fixed") else "no fix yet"
    return f"{p['name']} {p.get('installed') or ''}".rstrip() + f": {', '.join(parts)} ({fix})"


def _container_lines(ordered: list[tuple[str, dict[str, Any]]],
                     users: dict[str, list[dict[str, Any]]]) -> tuple[list[str], int]:
    """One line per running container with critical or high
    vulnerabilities, worst first, and how many containers have none."""
    rows = []
    clean = 0
    for digest, entry in ordered:
        if not entry.get("ok"):
            continue
        counts, fixable = entry.get("counts") or {}, entry.get("fixable") or {}
        for u in users.get(digest) or []:
            if u.get("state") != "running":
                continue
            if not (counts.get("critical") or counts.get("high")):
                clean += 1
                continue
            parts = [f"{counts[level]} {level}" + (f" ({fixable[level]} fixable)" if fixable.get(level) else "")
                     for level in ("critical", "high") if counts.get(level)]
            packages, _ = scans.package_summary(entry)
            top = ", ".join(f"{p['name']} ({p['critical'] + p['high']})" for p in packages[:3])
            rows.append(((-(fixable.get("critical") or 0), -(counts.get("critical") or 0),
                          -(fixable.get("high") or 0), -(counts.get("high") or 0), u["container"], u["node"]),
                         f"  {u['container']} on {u['node']}: {', '.join(parts)}" + (f". Mostly in: {top}" if top else "")))
    return [line for _, line in sorted(rows)], clean


def report(state: Any, now: float | None = None) -> str:
    now = time.time() if now is None else now
    older = scans.outrun(state.db)  # kept only to compare updates with
    done = {d: e for d, e in scans.scans(state.db).items() if d not in older}
    users = _users(state)
    accepted = {f["key"] for f in audit.findings(state) if f.get("rule") == "image_cves" and f.get("accepted")}
    hub = state.settings.hub_name

    lines = ["Ops vulnerability report", f"Hub: {hub}", f"Created: {_when(now)}", ""]
    if not done:
        lines.append("No image has been scanned yet. Image scans need the scanner worker; see the deploy guide.")
        return "\n".join(lines) + "\n"

    ordered = sorted(done.items(), key=_sort_key)
    totals = {level: 0 for level in LEVELS}
    fixable_totals = {level: 0 for level in LEVELS}
    kernel = {level: 0 for level in LEVELS}
    for entry in done.values():
        for level in LEVELS:
            totals[level] += (entry.get("counts") or {}).get(level) or 0
            fixable_totals[level] += (entry.get("fixable") or {}).get(level) or 0
            kernel[level] += (entry.get("kernel") or {}).get(level) or 0
    failed = sum(1 for e in done.values() if not e.get("ok"))
    unchecked = [d for d, e in ordered if unverified(e)]
    lines.append(f"Images scanned: {len(done) - failed}" + (f" ({failed} more could not be scanned)" if failed else ""))
    lines.append("Vulnerabilities: " + _counts(totals, fixable_totals))
    if any(kernel.values()):
        lines.append("Only in kernel packages (not counted above; containers use the host's kernel): "
                     + _counts(kernel))
    if unchecked:
        lines.append(f"Unverified: {len(unchecked)} image(s) where the scanner found nothing it could check; "
                     "their zero is not a clean result.")
    lines.append("Each vulnerability is counted once per image, however many packages it is in.")
    lines.append("Details are kept for critical and high vulnerabilities; medium and low are counted only.")
    lines.append("")

    pinned_lines = []
    for digest, entry in ordered:
        if not entry.get("ok") or not (entry.get("fixable") or {}).get("critical"):
            continue
        for u in users.get(digest) or []:
            if u["pinned"]:
                pinned_lines.append(f"  {u['container']} on {u['node']}: {entry['fixable']['critical']} fixable "
                                    f"critical. {scans.pinned_advice(u['pinned'])}")
    if pinned_lines:
        lines.append("Pinned images with fixable critical vulnerabilities")
        lines.append("(the update checker can't flag these: pulling the same reference again brings no fix)")
        lines.extend(pinned_lines)
        lines.append("")

    container_lines, clean = _container_lines(ordered, users)
    if container_lines:
        lines.append("By container (critical and high, worst first)")
        lines.extend(container_lines)
        if clean:
            lines.append(f"  {clean} more running container(s) have no critical or high vulnerabilities.")
        lines.append("")

    for digest, entry in ordered:
        lines.append(RULE)
        lines.append(f"Image: {entry.get('image') or '?'} ({entry.get('arch') or '?'})")
        lines.append(f"Digest: {digest}")
        running = users.get(digest) or []
        if running:
            for u in running:
                notes = []
                if u["key"] in accepted:
                    notes.append("accepted")
                if u["pinned"]:
                    notes.append("pinned by digest" if u["pinned"]["by"] == "digest" else "pinned to a version tag")
                lines.append(f"Used by: {u['container']} on {u['node']}" + (f" ({', '.join(notes)})" if notes else ""))
        else:
            lines.append("Used by: no running container reports this image now")
        scanner = f"{entry.get('scanner') or 'scanner'} {entry.get('scanner_version') or ''}".strip()
        lines.append(f"Scanned: {_when(entry.get('scanned_at'))} with {scanner}"
                     + (f", database from {entry['db_updated_at']}" if entry.get("db_updated_at") else ""))
        if not entry.get("ok"):
            lines.append(f"Scan failed: {entry.get('error') or 'no reason given'}")
            lines.append("")
            continue
        lines.append(f"Operating system: {entry.get('os') or 'none detected'}")
        if entry.get("checked"):
            lines.append(f"Checked: {', '.join(entry['checked'])}")
        why = unverified(entry)
        if why:
            lines.append("UNVERIFIED: " + why)
        counts, fixable = entry.get("counts") or {}, entry.get("fixable") or {}
        lines.append("Found: " + _counts(counts, fixable))
        if any((entry.get("kernel") or {}).values()):
            lines.append("Only in kernel packages (not runtime-relevant in a container): " + _counts(entry["kernel"]))
        vulns = scans.merge_vulns(entry.get("vulns") or [])
        serious = (counts.get("critical") or 0) + (counts.get("high") or 0)
        packages, partial = scans.package_summary(entry)
        if packages:
            lines.append("")
            lines.append("Critical and high by package" + (f" (from the {len(vulns)} listed below only)" if partial else "")
                         + ":")
            lines.extend(f"  {_package_line(p)}" for p in packages)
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
        elif not serious and not why:
            lines.append("No critical or high vulnerabilities.")
        lines.append("")
    return "\n".join(lines) + "\n"


def filename(now: float | None = None) -> str:
    return time.strftime("ops-vulnerabilities-%Y-%m-%d.txt", time.localtime(time.time() if now is None else now))
