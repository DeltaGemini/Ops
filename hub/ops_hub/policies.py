# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update policies: which containers the primary hub updates by itself.

Each container has one policy:

- `manual` (the default): Ops only lists the update.
- `auto-patch`: update automatically when the image behind the container's
  tag changed and the tag names a version (`10.11`, `16-alpine`, `v2`), so
  the tag itself keeps the update within that version.
- `auto-all`: also follow tags that don't name a version (`latest`,
  `stable`), where a moved tag can mean a new major version.

Ops never edits compose files, so an automatic update only ever pulls the
tag the container already uses and recreates it, exactly like a manual one.
A newer tag (10.11 → 10.12) stays a manual change in the deploy backend.

Automatic updates run on the primary only, right after each update check,
and only where a rollback copy can be kept. Each runs as an ordinary update
job marked automatic, so it is in the history and can be rolled back. A
container is tried once per new image: a failed automatic update is not
retried until the registry has another new image for it.

Automatic updates can be held to a time window (hours, hub local time),
such as 03 to 05: outside it they wait, and the hub starts them once the
window opens. Containers on a snoozed node wait until the snooze ends.

Policies are a setting, so a standby gets them with the setup copy (and
uses them only after a takeover).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .commands import is_self_image
from .dashboard import build_nodes
from .db import serialized
from .monitor import snoozed_until
from .registry import is_version, parse_ref
from .scans import in_window
from .stacks import modes as stack_modes
from .stacks import project_of, together
from .updates import SETTING as RESULTS_SETTING
from .updates import image_key, node_arch

log = logging.getLogger("ops.policies")

SETTING = "update_policies"
ATTEMPTS_META = "auto_update_attempts"
POLICIES = ("manual", "auto-patch", "auto-all")
DEFAULT = "manual"

# {"start": hour, "end": hour} (hub local time; end exclusive, may wrap past
# midnight), or absent for any time.
WINDOW_SETTING = "auto_update_window"

NO_ROLLBACK_NOTE = "Skipped: no rollback copy could be kept (Docker no longer has the image it runs)."


def get_policies(db: Any) -> dict[str, str]:
    raw = db.get_setting(SETTING) or {}
    return {k: v for k, v in raw.items() if v in POLICIES and v != DEFAULT}


def get_window(db: Any) -> tuple[int, int] | None:
    raw = db.get_setting(WINDOW_SETTING)
    if not isinstance(raw, dict):
        return None
    start, end = raw.get("start"), raw.get("end")
    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start <= 23 or not 0 <= end <= 24:
        return None
    return None if start == end % 24 else (start, end)


@serialized
def set_window(db: Any, window: tuple[int, int] | None) -> None:
    if window is None:
        db.set_setting(WINDOW_SETTING, None)
        return
    start, end = window
    if not 0 <= start <= 23 or not 0 <= end <= 24 or start == end % 24:
        raise ValueError("the window needs a start hour from 0 to 23 and a different end hour")
    db.set_setting(WINDOW_SETTING, {"start": start, "end": end})


def policy_for(policies: dict[str, str], key: str) -> str:
    return policies.get(key, DEFAULT)


@serialized
def set_policy(db: Any, key: str, policy: str) -> None:
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}")
    policies = get_policies(db)
    if policy == DEFAULT:
        policies.pop(key, None)
    else:
        policies[key] = policy
    db.set_setting(SETTING, dict(sorted(policies.items())))


def auto_note(policy: str, container: dict[str, Any], update: dict[str, Any] | None) -> str | None:
    """Why this policy won't update the container by itself, or None when
    it will (or would, once the registry has a new image for its tag)."""
    if policy == DEFAULT:
        return None
    if is_self_image(container.get("image")):
        return "Ops updates its own agent and hub only when you ask."
    if update is None:
        return "Not checked for updates (label ops.updates=off)."
    ref = parse_ref(container.get("image", ""))
    if ref is not None and ref.digest:
        return ("It's pinned by digest in your deploy backend, so updating can't move it; remove the @sha256:… part "
                "there to let it follow its tag.")
    status = update.get("status")
    tag = update.get("tag")
    if status == "untagged" and policy == "auto-patch":
        return "Its tag points to a newer image, but Ops can't tell which tag; update it by hand."
    if policy == "auto-patch" and tag and not is_version(tag):
        return f"The tag {tag} doesn't name a version, so auto-patch leaves it alone; choose auto-all to follow it."
    if status in ("newer", "major"):
        return "A newer tag needs a change in your deploy backend; automatic updates only follow the tag it uses."
    return None


def target(container: dict[str, Any], arch: str, update: dict[str, Any], results: dict[str, Any]) -> str | None:
    """What an automatic update would move the container to, used to try
    each new image only once."""
    status = update.get("status")
    if status == "untagged":
        return f"untagged:{container.get('image_id') or container.get('image')}"
    if status != "update":
        return None
    ref = parse_ref(container.get("image", ""))
    entry = (results.get("images") or {}).get(image_key(ref, arch)) if ref else None
    ids = (entry or {}).get("ids") or {}
    top = ids.get("index") or ids.get("manifest")
    return f"update:{top}" if top else None


def candidates(state: Any) -> list[tuple[str, str]]:
    """(container key, target) for every container its policy says to
    update now and that hasn't been tried for that image yet."""
    db = state.db
    policies = get_policies(db)
    if not policies:
        return []
    results = db.get_setting(RESULTS_SETTING) or {}
    attempts = _attempts(db)
    snapshots = {n.name: n.snapshot for n in db.list_nodes()}
    out: list[tuple[str, str]] = []
    for n in build_nodes(state, with_widgets=False):
        if snoozed_until(db, n["name"]):
            continue  # someone is working on that node: wait for the snooze to end
        arch = node_arch(snapshots.get(n["name"]))
        for c in n["containers"]:
            policy = policy_for(policies, c["key"])
            update = c.get("update")
            if policy == DEFAULT or update is None or auto_note(policy, c, update):
                continue
            goal = target(c, arch, update, results)
            if goal is None or attempts.get(c["key"]) == goal:
                continue
            if state.commands.why_not(n["name"], c):
                continue  # offline or no executor: try again after the next check
            out.append((c["key"], goal))
    return _whole_stacks(state, out)


def _whole_stacks(state: Any, found: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Drop containers whose stack updates together but has another member
    with an update that its policy doesn't allow yet: the stack waits until
    all of them can go, so it is never left half updated."""
    keys = {k for k, _ in found}
    modes = stack_modes(state.db)
    held: set[tuple[str, str]] = set()
    stack_of: dict[str, tuple[str, str]] = {}
    for n in build_nodes(state, with_widgets=False):
        for c in n["containers"]:
            project = project_of(c)
            if not project or not together(modes, n["name"], project) or is_self_image(c.get("image")):
                continue
            stack_of[c["key"]] = (n["name"], project)
            pending = (c.get("update") or {}).get("status") == "update" and not state.commands.cannot_update(c)
            if pending and c["key"] not in keys:
                held.add((n["name"], project))
    if held:
        log.info("automatic updates wait for %d stack(s) with members set to manual", len(held))
    return [(k, goal) for k, goal in found if stack_of.get(k) not in held]


def _attempts(db: Any) -> dict[str, str]:
    try:
        return json.loads(db.get_meta(ATTEMPTS_META) or "{}")
    except ValueError:
        return {}


def _remember(db: Any, tried: dict[str, str]) -> None:
    attempts = _attempts(db)
    attempts.update(tried)
    keep = set(get_policies(db))
    db.set_meta(ATTEMPTS_META, json.dumps({k: v for k, v in attempts.items() if k in keep}, separators=(",", ":")))


async def run_automatic(state: Any, now: float | None = None) -> dict[str, Any] | None:
    """Start an automatic update job for whatever the policies allow.
    Returns the job, or None when there is nothing to do (or it isn't the
    time window for automatic updates)."""
    if not state.writable or state.jobs is None:
        return None
    window = get_window(state.db)
    if window is not None and not in_window(window, time.time() if now is None else now):
        log.info("automatic updates wait for their window (%02d-%02d)", *window)
        return None
    if any(j.get("status") == "running" for j in state.db.list_jobs(20)):
        log.info("an update job is running; automatic updates wait for the next check")
        return None
    found = candidates(state)
    if not found:
        return None
    keys = [k for k, _ in found]
    previews = {p["key"]: p for p in await state.jobs.preview(keys)}
    skipped: dict[str, str] = {}
    for k in keys:
        p = previews.get(k) or {}
        if not p.get("ok"):
            skipped[k] = f"Skipped: the preview failed ({p.get('error') or 'no reason given'})."
        elif p.get("no_rollback"):
            skipped[k] = NO_ROLLBACK_NOTE
    _remember(state.db, dict(found))
    job = state.jobs.start("update", keys, automatic=True, skipped=skipped)
    log.info("automatic update job %s: %d container(s), %d skipped", job["id"], len(keys), len(skipped))
    return job
