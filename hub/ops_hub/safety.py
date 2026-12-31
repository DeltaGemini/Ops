# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether an automatic update may go ahead: now, later, or only by hand.

No check can prove an update is safe. These hold back the riskier ones:

- **Waiting period** (3 days unless the owner changes it), counted from
  when the hub first saw the new image, so a bad release has time to be
  noticed and replaced. An image rebuilt more often than that would never
  get through, so after three waiting periods in all, 12 hours is enough.
- **Held for the owner**: a jump to a new major version, release notes that
  mention breaking changes, or critical (or exploited) vulnerabilities the
  running image doesn't have. With a scanner worker, an image that couldn't
  be scanned is held too once its wait is over: no result isn't a good one.

Security fixes shorten the wait, but never skip the reasons to hold:

- fixing a vulnerability attackers are known to use (exploited.py): no wait;
- fixing any other critical vulnerability, and adding none: 1 day. Not zero,
  because most images fix some critical vulnerability in most releases, so
  that would skip the wait for nearly everything.

A fix only counts when both images were scanned and the lists are complete.
What was seen, and when, is kept in this hub's `meta` table: after a
takeover the standby starts its waits again.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from . import releases, scans
from .db import serialized
from .registry import Client, RegistryError, parse_ref
from .vulnreport import unverified

WAIT_SETTING = "auto_update_wait"
DEFAULT_WAIT = 3
MAX_WAIT = 30
WATCH_META = "auto_update_watch"

DAY = 86400.0
CRITICAL_FIX_DAYS = 1
CAP_WAITS = 3
CAP_MINIMUM = 12 * 3600.0
RETRY_FACTS = 3600.0
FORGET_AFTER = 14 * DAY

_VERSION = re.compile(r"^v?(\d+)\.\d+")


def get_wait(db: Any) -> int:
    raw = db.get_setting(WAIT_SETTING)
    ok = isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= MAX_WAIT
    return raw if ok else DEFAULT_WAIT


def set_wait(db: Any, days: int) -> None:
    if not 0 <= days <= MAX_WAIT:
        raise ValueError(f"the wait must be 0 to {MAX_WAIT} days")
    db.set_setting(WAIT_SETTING, days)


# --- what was seen, and when --------------------------------------------------


def watched(db: Any) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(db.get_meta(WATCH_META) or "{}")
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(db: Any, records: dict[str, dict[str, Any]]) -> None:
    db.set_meta(WATCH_META, json.dumps(records, separators=(",", ":")))


@serialized
def observe(db: Any, goals: dict[str, str], settled: set[str], now: float) -> None:
    """Record the image each container would move to (`goals`), keeping the
    time it was first seen, and forget containers that are up to date
    (`settled`). One that is merely missing or couldn't be checked keeps its
    record for a while, so a registry hiccup doesn't restart its wait."""
    before = watched(db)
    after = {k: r for k, r in before.items()
             if k not in settled and now - float(r.get("at") or 0) < FORGET_AFTER}
    for key, goal in goals.items():
        old = before.get(key)
        if old and old.get("target") == goal:
            after[key] = {**old, "at": now}
        else:
            after[key] = {"target": goal, "seen": now, "behind": (old or {}).get("behind", now), "at": now}
    if after != before:
        _save(db, after)


@serialized
def _change(db: Any, key: str, goal: str, **fields: Any) -> None:
    records = watched(db)
    if (records.get(key) or {}).get("target") == goal:  # else it moved on meanwhile
        records[key].update(fields)
        _save(db, records)


def mark_alerted(db: Any, key: str, goal: str, kind: str) -> None:
    told = (watched(db).get(key) or {}).get("alerted") or []
    _change(db, key, goal, alerted=sorted({*told, kind}))


# --- facts that need the network ----------------------------------------------


def _major(version: str | None) -> int | None:
    """The major version, or None when it isn't one (a hash, or a year)."""
    m = _VERSION.match(version or "")
    return int(m.group(1)) if m and int(m.group(1)) < 1000 else None


def look_up(state: Any, container: dict[str, Any], update: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """The new image's version (its label, from the registry) and which
    releases up to it mention breaking changes (from GitHub). Blocking."""
    out: dict[str, Any] = {"at": time.time(), "from": releases.current_version(container, update), "to": None,
                           "breaking": [], "retry": False}
    ref = parse_ref(container.get("image", ""))
    config = (entry.get("ids") or {}).get("config")
    if ref is not None and config:
        client = Client(private_ok=frozenset(state.settings.private_registries))
        try:
            out["to"] = client.labels(ref, config).get(releases.VERSION_LABEL) or None
        except RegistryError:
            out["retry"] = True
        finally:
            client.close()
    if releases.github_repo(update.get("source")) and out["from"]:
        notes = state.release_notes.for_container(container, update)
        out["retry"] = out["retry"] or bool(notes["error"])
        if notes["current_known"]:
            top = releases._numbers(out["to"] or "")
            out["breaking"] = [
                r["tag"] for r in notes["releases"]
                if r["breaking"] and (top is None or (releases._numbers(r["tag"] or "") or ()) <= top)
            ][:5]
    return out


def refresh_facts(state: Any, items: list[dict[str, Any]], now: float) -> None:
    """Look up what isn't known yet. `items` come from policies.pending()."""
    records = watched(state.db)
    for i in items:
        facts = (records.get(i["key"]) or {}).get("facts")
        if facts and not (facts.get("retry") and now - float(facts.get("at") or 0) >= RETRY_FACTS):
            continue
        found = {**look_up(state, i["container"], i["update"], i["entry"]), "at": now}
        _change(state.db, i["key"], i["target"], facts=found)


# --- comparing scans ------------------------------------------------------------


def _ids(scan: dict[str, Any], severity: str) -> tuple[set[str], bool]:
    """The scan's vulnerabilities of one severity, and whether that's all."""
    kept = (scan.get("ids_by_severity") or {}).get(severity)
    if kept is None:  # scanned before 0.50, which kept only the first 50
        kept = [v["id"] for v in scan.get("vulns") or [] if v.get("severity") == severity]
    return set(kept), len(set(kept)) >= ((scan.get("counts") or {}).get(severity) or 0)


def compare(container: dict[str, Any], entry: dict[str, Any], done: dict[str, dict[str, Any]],
            known: frozenset[str]) -> dict[str, Any]:
    """What the new image fixes and adds, compared with the running one:
    `exploited` and `fixed` (only when certain), `added`, and `problem` when
    the scans can't answer."""
    out: dict[str, Any] = {"exploited": [], "fixed": [], "added": [], "problem": None}
    digest = (entry.get("ids") or {}).get("manifest")
    new = done.get(digest or "")
    if not new:
        return {**out, "problem": "the new image hasn't been scanned yet"}
    if not new.get("ok"):
        return {**out, "problem": "the new image couldn't be scanned"}
    crit, crit_all = _ids(new, "critical")
    high, high_all = _ids(new, "high")
    running = container.get("image_id")
    old = next((s for d, s in done.items()
                if d != digest and s.get("ok") and running and running in (s.get("image_ids") or [])), None)
    if old is None:
        if crit:
            out["problem"] = (f"the new image has {len(crit)} critical vulnerabilit{'y' if len(crit) == 1 else 'ies'}, "
                              "and there is no scan of the running one to compare with")
        return out
    old_crit, _ = _ids(old, "critical")
    old_high, _ = _ids(old, "high")
    if unverified(new):
        if not unverified(old):
            out["problem"] = "the scanner found nothing it could check in the new image"
        return out
    before, after = old_crit | old_high, crit | high
    # New to the image: a critical one it didn't have at any severity kept,
    # or any that attackers are known to use.
    out["added"] = sorted((crit - before) | ((after - before) & known))
    if crit_all and high_all:
        out["exploited"] = sorted((before - after) & known)
        out["fixed"] = sorted(old_crit - after)
    return out


# --- the decision -----------------------------------------------------------------


def _list(ids: list[str]) -> str:
    return ", ".join(ids[:3]) + (f" and {len(ids) - 3} more" if len(ids) > 3 else "")


def _when(t: float) -> str:
    return time.strftime("%d %b %H:%M", time.localtime(t))


def decide(item: dict[str, Any], record: dict[str, Any] | None, scan: dict[str, Any] | None, wait: int,
           now: float) -> dict[str, Any]:
    """`state` (ready, waiting or held), `text` saying why, `urgent` (it
    fixes an exploited vulnerability), `early` (a security fix shortened its
    wait) and `overdue` (its wait is over). `scan` is compare()'s answer, or
    None without a scanner worker."""
    record = record or {"seen": now, "behind": now}
    facts = record.get("facts")
    found = scan or {"exploited": [], "fixed": [], "added": [], "problem": None}
    urgent = bool(found["exploited"])
    important = bool(found["fixed"]) and not found["added"]

    days = 0 if urgent else min(wait, CRITICAL_FIX_DAYS) if important else wait
    until = record["seen"] + days * DAY
    if days:
        until = min(until, max(record["behind"] + CAP_WAITS * wait * DAY, record["seen"] + CAP_MINIMUM))
    over = now >= until

    risks = []
    if found["added"]:
        risks.append(f"it adds vulnerabilities the running image doesn't have ({_list(found['added'])})")
    if facts:
        a, b = _major(facts.get("from")), _major(facts.get("to"))
        if a is not None and b is not None and b > a:
            risks.append(f"it goes from version {facts['from']} to {facts['to']}, a new major version")
        if facts.get("breaking"):
            risks.append(f"release notes mention breaking changes ({', '.join(facts['breaking'])})")
    if scan is not None and item.get("untagged"):
        risks.append("Ops can't tell which image it would move to, so it can't be checked")
    elif found["problem"] and over:
        risks.append(found["problem"])

    fixes = f"fixes {_list(found['exploited'])}, which attackers are known to use" if urgent else ""
    out = {"urgent": urgent, "early": urgent or (important and wait > days), "overdue": over, "until": until}
    if risks:
        lead = f"Urgent: it {fixes}. " if urgent else ""
        return {**out, "state": "held", "text": f"{lead}Held for you to decide: {'; '.join(risks)}."}
    if facts is None:
        return {**out, "state": "waiting", "text": "Waiting: its version and release notes haven't been checked yet."}
    if urgent:
        return {**out, "state": "ready", "text": f"Urgent, so it doesn't wait: it {fixes}."}
    if not over:
        n = len(found["fixed"])
        why = (f"It fixes {n} critical vulnerabilit{'y' if n == 1 else 'ies'}, so it waits less than usual."
               if out["early"] else "New images wait in case a problem turns up.")
        return {**out, "state": "waiting", "text": f"Installs after {_when(until)}. {why}"}
    return {**out, "state": "ready", "text": "Its waiting period is over." if wait else "Passed the checks."}


def highlights(record: dict[str, Any] | None, found: dict[str, Any] | None) -> list[dict[str, str]]:
    """What someone about to update by hand should see first, most
    important first, as {tone, text}: `critical` for an urgent fix or new
    vulnerabilities, `warning` for changes that may need work, `healthy`
    for other security fixes and `muted` for what couldn't be checked."""
    facts = (record or {}).get("facts") or {}
    out: list[tuple[str, str]] = []
    unknown: list[str] = []
    if found:
        if found["exploited"]:
            out.append(("critical", f"Urgent: fixes {_list(found['exploited'])}, which attackers are known to use."))
        if found["added"]:
            out.append(("critical", f"Adds vulnerabilities the running image doesn't have: {_list(found['added'])}."))
    a, b = _major(facts.get("from")), _major(facts.get("to"))
    if a is not None and b is not None and b > a:
        out.append(("warning", f"New major version: {facts['from']} to {facts['to']}. Check the upgrade notes first."))
    if facts.get("breaking"):
        out.append(("warning", f"Release notes mention breaking changes: {', '.join(facts['breaking'])}."))
    if found:
        fixed = [i for i in found["fixed"] if i not in found["exploited"]]
        if fixed:
            n = len(fixed)
            out.append(("healthy", f"Important: fixes {n} critical vulnerabilit{'y' if n == 1 else 'ies'} ({_list(fixed)})."))
        if found["problem"]:
            unknown.append(found["problem"])
    if not facts or facts.get("retry"):
        unknown.append("its version or release notes couldn't be read")
    if unknown:
        out.append(("muted", f"Not fully checked: {'; '.join(unknown)}."))
    return [{"tone": tone, "text": text} for tone, text in out]


def scanning(db: Any) -> bool:
    return bool(scans.workers(db))
