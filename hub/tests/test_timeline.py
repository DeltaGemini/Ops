# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "what changed" timeline."""

from __future__ import annotations

import time

from ops_hub import actions, timeline

from .test_audit import _c, _node


def test_events_from_outages_jobs_actions_and_findings(state, admin):
    t0 = time.time() - 3600
    db = state.db
    db.add_node("node-b", "opsn_other")
    oid = db.open_outage("node-b", t0 + 60)
    db.close_outage(oid, t0 + 360)
    db.open_outage("hub:hub-b", t0 + 400)
    db.open_outage("node-b", t0 - 7200)  # started before: only its end would count
    db.save_job({"id": "j1", "kind": "update", "automatic": True, "created_at": t0 + 500, "finished_at": t0 + 600,
                 "status": "done", "items": [
                     {"key": "node-a/app", "node": "node-a", "container": "app", "status": "done", "steps": []},
                     {"key": "node-a/db", "node": "node-a", "container": "db", "status": "unchanged", "steps": []}]})
    db.save_job({"id": "j2", "kind": "restart", "created_at": t0 + 700, "finished_at": t0 + 720,
                 "status": "failed", "items": [
                     {"key": "node-b/web", "node": "node-b", "container": "web", "status": "failed", "steps": []}]})
    db.save_job({"id": "old", "kind": "update", "created_at": t0 - 900, "finished_at": t0 - 800,
                 "status": "done", "items": []})
    actions._record(db, {"action": "wake-b", "name": "Wake node-b", "kind": "wake", "at": t0 + 800, "by": "admin",
                         "node": "node-b", "status": "done", "error": None})
    _node(state, [_c(privileged=True, user="")])
    from ops_hub import audit

    audit.new_findings(state, t0 - 10)  # first run only records
    seen = {f["id"]: t0 + 900 for f in audit.findings(state)}
    import json

    db.set_meta(audit.SEEN_META, json.dumps(seen))

    got = timeline.events(state, t0, now=t0 + 1000)
    assert [(e["kind"], e["title"]) for e in got] == [
        ("findings", "2 new security findings"),
        ("action", "Wake node-b"),
        ("job", "Restart failed for 1 of 1 container"),
        ("job", "1 container updated automatically"),
        ("offline", "Hub hub-b went offline"),
        ("online", "node-b came back"),
        ("offline", "node-b went offline"),
    ]
    assert got[0]["tone"] == "critical" and "Runs privileged (app on node-a)" in got[0]["detail"]
    assert got[3]["detail"] == "app on node-a" and got[3]["node"] == "node-a"
    assert got[5]["detail"] == "after 5 min" and got[4]["node"] is None

    r = admin.get("/api/v1/timeline", params={"since": t0})
    assert r.status_code == 200 and len(r.json()["events"]) == 7
    # At most 30 days back.
    assert admin.get("/api/v1/timeline", params={"since": 0}).json()["since"] > time.time() - 31 * 86400
