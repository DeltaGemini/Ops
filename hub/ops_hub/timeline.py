# SPDX-License-Identifier: AGPL-3.0-or-later
"""What changed: a timeline of events since a given time.

Built on request from what the hub already keeps (outages, update jobs,
action runs and when each security finding was first seen), so nothing
new is stored. The dashboard uses it for "Since your last visit"; the
browser remembers when that was.
"""

from __future__ import annotations

import time
from typing import Any

from .monitor import duration

# Enough for a few busy days; older events are on the History page.
LIMIT = 200
JOB_VERBS = {"update": "updated", "rollback": "rolled back", "start": "started", "stop": "stopped",
             "restart": "restarted"}
JOB_FAILED = {"update": "Update", "rollback": "Rollback", "start": "Start", "stop": "Stop", "restart": "Restart"}


def who(db: Any, node: str) -> str:
    """How an outage names what went offline: "Hub NAME" or the node."""
    return f"Hub {node[4:]}" if node.startswith("hub:") else db.node_label(node)


def _outages(db: Any, since: float) -> list[dict[str, Any]]:
    out = []
    for o in db.list_outages(since=since, limit=LIMIT):
        if o["source"] != "hub":
            continue
        name = who(db, o["node"])
        node = None if o["node"].startswith("hub:") else o["node"]
        if o["started_at"] >= since:
            lasted = f"for {duration(o['ended_at'] - o['started_at'])}" if o["ended_at"] else "still offline"
            out.append({"at": o["started_at"], "kind": "offline", "tone": "warning", "node": node,
                        "title": f"{name} went offline", "detail": lasted})
        if o["ended_at"] and o["ended_at"] >= since:
            out.append({"at": o["ended_at"], "kind": "online", "tone": "healthy", "node": node,
                        "title": f"{name} came back", "detail": f"after {duration(o['ended_at'] - o['started_at'])}"})
    return out


def _jobs(db: Any, since: float) -> list[dict[str, Any]]:
    labels = db.node_labels()
    out = []
    for job in db.list_jobs(LIMIT):
        if not job.get("finished_at") or job["finished_at"] < since or job["status"] == "skipped":
            continue
        kind = job.get("kind", "update")
        items = [i for i in job["items"] if i["status"] != "skipped"]
        changed = [i for i in items if i["status"] == "done"]
        bad = [i for i in items if i["status"] not in ("done", "unchanged")]
        names = ", ".join(f"{i['container']} on {labels.get(i['node'], i['node'])}" for i in (bad or changed or items)[:3])
        more = len(bad or changed or items) - 3
        detail = names + (f" and {more} more" if more > 0 else "")
        auto = " automatically" if job.get("automatic") else ""
        nodes = sorted({i["node"] for i in items})
        if bad:
            title = f"{JOB_FAILED.get(kind, 'Job')} failed for {len(bad)} of {len(items)} container{'s' if len(items) != 1 else ''}"
            tone = "critical"
        elif changed:
            title = f"{len(changed)} container{'s' if len(changed) != 1 else ''} {JOB_VERBS.get(kind, 'changed')}{auto}"
            tone = "healthy"
        else:
            title = f"Checked {len(items)} container{'s' if len(items) != 1 else ''}: already up to date"
            tone = "info"
        out.append({"at": job["finished_at"], "kind": "job", "tone": tone, "title": title, "detail": detail,
                    "node": nodes[0] if len(nodes) == 1 else None, "job": job["id"]})
    return out


def _actions(db: Any, since: float) -> list[dict[str, Any]]:
    from .actions import runs

    out = []
    for r in runs(db):
        if not isinstance(r.get("at"), (int, float)) or r["at"] < since:
            continue
        ok = r.get("status") == "done"
        out.append({"at": r["at"], "kind": "action", "tone": "info" if ok else "critical", "node": r.get("node"),
                    "title": r.get("name") or "Action", "detail": "sent" if ok else (r.get("error") or "failed")})
    return out


def _findings(db: Any, items: list[dict[str, Any]], since: float) -> list[dict[str, Any]]:
    """New open findings, one event per check that found them."""
    labels = db.node_labels()
    by_time: dict[float, list[dict[str, Any]]] = {}
    for f in items:
        if f.get("first_seen") and f["first_seen"] >= since and not f["accepted"]:
            by_time.setdefault(f["first_seen"], []).append(f)
    out = []
    for at, found in by_time.items():
        worst = found[0]["severity"]  # findings come worst first
        places = ", ".join(f"{f['title']} ({f['container'] + ' on ' if f['container'] else ''}{labels.get(f['node'], f['node'])})"
                           for f in found[:3])
        more = len(found) - 3
        out.append({"at": at, "kind": "findings",
                    "tone": "critical" if worst in ("critical", "high") else "warning" if worst == "medium" else "info",
                    "node": found[0]["node"] if len({f["node"] for f in found}) == 1 else None,
                    "title": f"{len(found)} new security finding{'s' if len(found) != 1 else ''}",
                    "detail": places + (f" and {more} more" if more > 0 else "")})
    return out


def events(state: Any, since: float, now: float | None = None) -> list[dict[str, Any]]:
    """Every event since `since`, newest first, at most LIMIT."""
    from . import audit

    now = time.time() if now is None else now
    db = state.db
    out = [*_outages(db, since), *_jobs(db, since), *_actions(db, since),
           *_findings(db, audit.findings(state), since)]
    out.sort(key=lambda e: e["at"], reverse=True)
    return out[:LIMIT]
