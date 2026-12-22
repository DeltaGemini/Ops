# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notifications about updates, after each update check.

Two kinds, both off until the owner turns them on (see ntfy.KINDS):

- `updates`: a container has an update waiting that Ops can apply, and
  its policy won't apply it automatically;
- `majors`: a container's image has a new major version (applied by
  changing the tag in the deploy backend).

Each container and image (or major version) is announced once. What was
announced is kept in the hub's own `meta` table, not in a setting, so it
isn't copied to the standby. The first check after this feature starts
only records what is already there, so turning it on doesn't send a
message for every old update.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .dashboard import build_nodes
from .policies import DEFAULT, auto_note, get_policies, policy_for

log = logging.getLogger("ops.updates")

SEEN_META = "update_alerts_seen"
MAX_LINES = 5


def found(state: Any) -> tuple[dict[str, str], dict[str, str]]:
    """({id: line} for waiting updates, {id: line} for new majors)."""
    policies = get_policies(state.db)
    waiting: dict[str, str] = {}
    majors: dict[str, str] = {}
    for n in build_nodes(state, with_widgets=False):
        for c in n["containers"]:
            u = c.get("update") or {}
            where = f"{c.get('name')} on {n['display_name']}"
            if u.get("waiting"):
                policy = policy_for(policies, c["key"])
                if policy == DEFAULT or auto_note(policy, c, u):
                    waiting[f"{c['key']}|{c.get('image_id') or u.get('tag') or ''}"] = where
            if u.get("major"):
                top = u["major"][0]  # highest first
                majors[f"{c['key']}|{top}"] = f"{where}: {u.get('image')} {top}"
    return waiting, majors


def _message(lines: list[str]) -> str:
    shown = lines[:MAX_LINES]
    if len(lines) > MAX_LINES:
        shown.append(f"and {len(lines) - MAX_LINES} more")
    return "\n".join(shown)


async def notify(state: Any) -> None:
    waiting, majors = found(state)
    raw = state.db.get_meta(SEEN_META)
    try:
        seen = json.loads(raw) if raw else None
    except ValueError:
        seen = None
    # Remember only what is still there, so an update that comes back later
    # is announced again.
    state.db.set_meta(SEEN_META, json.dumps({"updates": sorted(waiting), "majors": sorted(majors)}))
    if seen is None or not state.notifier.configured:
        return
    new_updates = [line for k, line in waiting.items() if k not in set(seen.get("updates") or [])]
    new_majors = [line for k, line in majors.items() if k not in set(seen.get("majors") or [])]
    if new_updates:
        n = len(new_updates)
        await state.notifier.send(
            f"{n} update{'s' if n != 1 else ''} waiting",
            _message(new_updates) + "\nSee the Updates page.",
            priority="low",
            tags=["arrow_up"],
            kind="updates",
        )
    if new_majors:
        n = len(new_majors)
        await state.notifier.send(
            f"{n} new major version{'s' if n != 1 else ''}",
            _message(new_majors) + "\nChange the tag in your deploy backend to move to it.",
            priority="low",
            tags=["sparkles"],
            kind="majors",
        )
