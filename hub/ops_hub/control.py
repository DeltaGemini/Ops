# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which hub is in control: manual takeover and hand-back.

Each hub has a configured role (`OPS_HUB_ROLE`) and an acting role, kept in
its database. Normally they're the same. Only two things change the acting
role, and both are someone confirming it in the UI:

- **Take over** (on the standby): its term becomes one higher than any term
  it knows of and it acts as primary. Executors refuse commands from older
  terms from then on, so the old primary can't change anything even if it
  comes back without knowing.
- **Hand back** (on the configured primary, once it's back and read-only):
  it starts a term higher again and acts as primary.

A hub that learns of a higher term held by the other hub steps down to
read-only by itself; that never gives it more power, only less. The
configured primary learns it from the standby's check-in; the standby
learns it from the check-in's answer. Neither hub ever raises itself.

While the standby is in control it pushes its setup and its update history
to the configured primary at each check-in, so the primary has the changes
before anyone hands control back.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

log = logging.getLogger("ops.control")

META = "control"
PEER_TERM_META = "peer_term"


def control(db: Any) -> dict[str, Any]:
    try:
        data = json.loads(db.get_meta(META) or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _save(db: Any, data: dict[str, Any]) -> None:
    db.set_meta(META, json.dumps(data, separators=(",", ":")))


def acting_role(configured: str, db: Any) -> str:
    acting = control(db).get("acting")
    return acting if acting in ("primary", "standby") else configured


def peer_term(db: Any) -> int:
    try:
        return int(db.get_meta(PEER_TERM_META) or "0")
    except ValueError:
        return 0


def note_peer_term(db: Any, term: Any) -> None:
    if isinstance(term, int) and term > peer_term(db):
        db.set_meta(PEER_TERM_META, str(term))


def _set_term(db: Any, term: int) -> None:
    db.set_meta("term", str(term))


class ControlError(RuntimeError):
    pass


def take_over(state: Any, now: float | None = None) -> dict[str, Any]:
    """The standby takes control. Only a configured standby that is
    currently read-only can."""
    now = time.time() if now is None else now
    db = state.db
    if state.settings.role != "standby":
        raise ControlError("Only the standby hub can take over.")
    if state.role == "primary":
        raise ControlError("This hub is already in control.")
    rep = state.replicator
    other = (rep.primary_name if rep else None) or db.get_meta("primary_name") or "the primary"
    known = max(db.term, peer_term(db), (rep.primary_term or 0) if rep else 0)
    term = known + 1
    _set_term(db, term)
    data = {"acting": "primary", "event": "took_over", "at": now, "term": term, "other": other}
    _save(db, data)
    log.warning("took over from %s: this hub is primary for term %d", other, term)
    return data


def hand_back(state: Any, now: float | None = None) -> dict[str, Any]:
    """The configured primary takes control back after a takeover."""
    now = time.time() if now is None else now
    db = state.db
    if state.settings.role != "primary":
        raise ControlError("Control is handed back on the primary hub.")
    if state.role == "primary":
        raise ControlError("This hub is already in control.")
    before = control(db)
    term = max(db.term, peer_term(db)) + 1
    _set_term(db, term)
    data = {
        "acting": "primary",
        "event": "took_back",
        "at": now,
        "term": term,
        "other": before.get("other"),
        # Kept so the page can still say what happened during the takeover.
        "takeover": {k: before.get(k) for k in ("other", "took_over_at", "takeover_term", "copied_at")},
    }
    _save(db, data)
    log.warning("took control back: this hub is primary for term %d", term)
    return data


def step_down(state: Any, other: str | None, their_term: int, took_over_at: float | None = None,
              now: float | None = None) -> dict[str, Any]:
    """The other hub holds a higher term: become read-only."""
    now = time.time() if now is None else now
    db = state.db
    note_peer_term(db, their_term)
    _set_term(db, max(db.term, their_term))
    before = control(db)
    if state.settings.role == "primary":
        data = {
            "acting": "standby",
            "event": "superseded",
            "at": now,
            "term": their_term,
            "other": other,
            "took_over_at": took_over_at or now,
            "takeover_term": their_term,
            "copied_at": before.get("copied_at") if before.get("event") == "superseded" else None,
            "copy_version": before.get("copy_version") if before.get("event") == "superseded" else None,
        }
        log.warning("%s took over (term %d); this hub is read-only until control is handed back",
                    other or "the standby", their_term)
    else:
        # The standby goes back to plain standby: forget the takeover.
        data = {"event": "handed_back", "at": now, "term": their_term, "other": other}
        log.warning("%s took control back (term %d); this hub is the standby again", other or "the primary", their_term)
    _save(db, data)
    return data


def should_step_down(state: Any, their_role: str, their_term: Any) -> bool:
    """True when this hub acts as primary but the other hub holds control
    with a higher term (or the same term, which the configured primary wins)."""
    if state.role != "primary" or their_role != "primary" or not isinstance(their_term, int):
        return False
    mine = state.db.term
    return their_term > mine or (their_term == mine and state.settings.role == "standby")


# --- the copy the standby pushes while it is in control ------------------------


def takeover_jobs(db: Any) -> list[dict[str, Any]]:
    """Update jobs run during the current takeover."""
    since = control(db).get("at") or 0
    return [j for j in db.list_jobs(200) if j.get("created_at", 0) >= since]


def copy_version(setup_version: str, jobs: list[dict[str, Any]]) -> str:
    blob = json.dumps([setup_version, jobs], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def build_copy(state: Any) -> dict[str, Any]:
    db = state.db
    c = control(db)
    jobs = takeover_jobs(db)
    setup = db.export_setup()
    return {
        "term": db.term,
        "hub_name": state.settings.hub_name,
        "took_over_at": c.get("at"),
        "version": copy_version(db.setup_version(), jobs),
        "setup": setup,
        "jobs": jobs,
    }


def accept_copy(state: Any, copy: dict[str, Any], now: float | None = None) -> None:
    """On the read-only configured primary: take in the controlling
    standby's setup and update history."""
    now = time.time() if now is None else now
    db = state.db
    c = control(db)
    if state.role == "primary" or c.get("event") != "superseded":
        raise ControlError("This hub is in control; it doesn't take copies.")
    term = copy.get("term")
    if not isinstance(term, int) or term < db.term:
        raise ControlError("That copy is from an older term.")
    setup = copy.get("setup")
    if not isinstance(setup, dict):
        raise ControlError("The copy has no setup.")
    db.import_setup(setup)
    jobs = [j for j in copy.get("jobs") or [] if isinstance(j, dict) and isinstance(j.get("id"), str)]
    for job in jobs[-200:]:
        db.save_job(job)
    c.update({"copied_at": now, "copy_version": str(copy.get("version") or "")[:32], "jobs_during": len(jobs)})
    _save(db, c)


def status(state: Any, now: float | None = None) -> dict[str, Any]:
    """For the UI: who is in control and what happened."""
    now = time.time() if now is None else now
    db = state.db
    c = control(db)
    out: dict[str, Any] = {
        "configured_role": state.settings.role,
        "role": state.role,
        "term": db.term,
        "event": c.get("event"),
        "at": c.get("at"),
        "other": c.get("other"),
    }
    if c.get("event") == "superseded":
        out.update(
            {
                "took_over_at": c.get("took_over_at"),
                "copied_at": c.get("copied_at"),
                "jobs_during": c.get("jobs_during", 0),
            }
        )
    if c.get("event") == "took_back":
        out["takeover"] = c.get("takeover")
    if c.get("event") == "took_over":
        out["jobs_during"] = len(takeover_jobs(db))
    return out
