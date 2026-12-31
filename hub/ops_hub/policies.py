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

Automatic updates run on the primary only, once the safety checks allow
it (a waiting period, and reasons to hold an update for the owner: see
safety.py), and only where a rollback copy can be kept. Each runs as an ordinary update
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

import asyncio
import json
import logging
import time
from typing import Any

from . import exploited, safety, scans
from .commands import is_self_image
from .dashboard import build_nodes
from .db import serialized
from .monitor import snoozed_until
from .registry import Client, RegistryError, is_version, parse_ref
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


def pending(state: Any, nodes: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], set[str]]:
    """Every container with a new image for the tag it uses, whatever its
    policy, and the keys of those that are up to date."""
    db = state.db
    policies = get_policies(db)
    results = db.get_setting(RESULTS_SETTING) or {}
    snapshots = {n.name: n.snapshot for n in db.list_nodes()}
    out: list[dict[str, Any]] = []
    settled: set[str] = set()
    for n in build_nodes(state, with_widgets=False) if nodes is None else nodes:
        arch = node_arch(snapshots.get(n["name"]))
        for c in n["containers"]:
            update = c.get("update")
            if update is None or is_self_image(c.get("image")):
                continue
            goal = target(c, arch, update, results)
            if goal is None:
                if update.get("status") in ("current", "newer", "major"):
                    settled.add(c["key"])
                continue
            ref = parse_ref(c.get("image", ""))
            entry = (results.get("images") or {}).get(image_key(ref, arch)) if ref else None
            policy = policy_for(policies, c["key"])
            out.append({"key": c["key"], "node": n["name"], "node_label": db.node_label(n["name"]), "container": c,
                        "update": update, "entry": entry or {}, "target": goal, "policy": policy,
                        "untagged": update.get("status") == "untagged",
                        "automatic": policy != DEFAULT and auto_note(policy, c, update) is None})
    return out, settled


def review(state: Any, items: list[dict[str, Any]], now: float | None = None) -> dict[str, dict[str, Any]]:
    """What safety.py decides for each of pending()'s containers. For ones
    Ops doesn't update by itself, only whether the update is urgent."""
    now = time.time() if now is None else now
    db = state.db
    records, wait, attempts = safety.watched(db), safety.get_wait(db), _attempts(db)
    done = scans.scans(db) if safety.scanning(db) else None
    known = exploited.known(db) if done is not None else frozenset()
    out = {}
    for i in items:
        record = records.get(i["key"])
        if record and record.get("target") != i["target"]:
            record = None
        found = safety.compare(i["container"], i["entry"], done, known) if done is not None else None
        v = safety.decide(i, record, found, wait, now)
        if not i["automatic"]:
            if not v["urgent"]:
                continue
            fixes = safety._list(found["exploited"])
            v.update(state="manual", text=f"Urgent: it fixes {fixes}, which attackers are known to use. "
                                          "Ops won't install it by itself.")
        elif attempts.get(i["key"]) == i["target"]:
            v.update(state="tried", text="Already tried automatically; see the history. It waits for you now.")
        out[i["key"]] = v
    return out


async def highlights(state: Any, keys: list[str], timeout: float = 12.0) -> dict[str, list[dict[str, str]]]:
    """safety.highlights() for containers someone is about to update,
    looking up first what isn't known yet, for at most `timeout` seconds."""
    items, settled = pending(state)
    safety.observe(state.db, {i["key"]: i["target"] for i in items}, settled, time.time())
    chosen = [i for i in items if i["key"] in keys]
    try:
        await asyncio.wait_for(asyncio.to_thread(safety.refresh_facts, state, chosen, time.time()), timeout)
    except TimeoutError:
        log.info("version and release notes lookups are still running; showing what is known")
    records = safety.watched(state.db)
    done = scans.scans(state.db) if safety.scanning(state.db) else None
    known = exploited.known(state.db)
    return {i["key"]: safety.highlights(
        records.get(i["key"]), None if done is None else safety.compare(i["container"], i["entry"], done, known))
        for i in chosen}


def candidates(state: Any, now: float | None = None) -> list[tuple[str, str]]:
    """(container key, target) for every container its policy and the safety
    checks say to update now and that hasn't been tried for that image yet."""
    if not get_policies(state.db):
        return []
    items, _ = pending(state)
    verdicts = review(state, items, now)
    ready: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    for i in items:
        if not i["automatic"] or snoozed_until(state.db, i["node"]):
            continue  # snoozed: someone is working on that node
        if state.commands.why_not(i["node"], i["container"]):
            continue  # offline or no executor: try again later
        verdict = verdicts[i["key"]]["state"]
        if verdict in ("ready", "waiting"):
            (ready if verdict == "ready" else waiting).append(i)
    # A security fix takes along the members of its stack that are only
    # waiting; ones held for the owner keep the whole stack back.
    modes = stack_modes(state.db)

    def stack(i: dict[str, Any]) -> tuple[str, str] | None:
        project = project_of(i["container"])
        return (i["node"], project) if project and together(modes, i["node"], project) else None

    early = {stack(i) for i in ready if verdicts[i["key"]]["early"]} - {None}
    records = safety.watched(state.db)
    ready += [i for i in waiting if stack(i) in early and (records.get(i["key"]) or {}).get("facts")]
    return _whole_stacks(state, [(i["key"], i["target"]) for i in ready])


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


def _moved(state: Any, found: list[tuple[str, str]], items: dict[str, dict[str, Any]]) -> set[str]:
    """Containers whose tag no longer points to the image that was checked
    (or can't be asked about): a pull would bring something else."""
    out: set[str] = set()
    client = Client(private_ok=frozenset(state.settings.private_registries))
    try:
        for key, _ in found:
            checked = items[key]["entry"].get("digest")
            ref = parse_ref(items[key]["container"].get("image", ""))
            if not checked or ref is None:
                continue
            try:
                if client.head_digest(ref) != checked:
                    out.add(key)
            except RegistryError as exc:
                log.info("not updating %s now: %s", key, exc)
                out.add(key)
    finally:
        client.close()
    return out


async def refresh(state: Any, now: float) -> None:
    """Record new images and look up what the safety checks need."""
    items, settled = pending(state)
    safety.observe(state.db, {i["key"]: i["target"] for i in items}, settled, now)
    if items and safety.scanning(state.db):
        await asyncio.to_thread(exploited.refresh, state, now)
    await asyncio.to_thread(safety.refresh_facts, state, [i for i in items if i["automatic"]], now)


async def _alert(state: Any, now: float, open_now: bool) -> None:
    """Tell the owner once per image about updates that need them: held
    ones once their wait is over, and urgent ones at once."""
    items, _ = pending(state)
    verdicts = review(state, items, now)
    going = {k for k, _ in candidates(state, now)} if open_now else set()
    records = safety.watched(state.db)
    urgent: list[tuple[dict[str, Any], str]] = []
    held: list[tuple[dict[str, Any], str]] = []
    for i in items:
        v = verdicts.get(i["key"])
        if v is None or v["state"] == "tried" or i["key"] in going or snoozed_until(state.db, i["node"]):
            continue
        told = (records.get(i["key"]) or {}).get("alerted") or []
        line = f"{i['container'].get('name')} on {i['node_label']}: {v['text']}"
        if v["urgent"] and "urgent" not in told:
            if v["state"] == "ready":
                line += (" It starts when the time window opens." if not open_now else
                         " It can't start yet: its node isn't available, or its stack has a container that is held or manual.")
            urgent.append((i, line))
        elif v["state"] == "held" and v["overdue"] and not v["urgent"] and "held" not in told:
            held.append((i, line))
    for kind, found, title, priority in (
        ("urgent", urgent, "Urgent security update", "high"),
        ("held", held, "Automatic update held for you", "default"),
    ):
        if not found:
            continue
        lines = [line for _, line in found[:5]] + ([f"and {len(found) - 5} more"] if len(found) > 5 else [])
        wanted = state.notifier.configured and state.notifier.wants("held")
        if wanted and not await state.notifier.send(title, "\n".join(lines) + "\nSee the Updates page.", priority=priority,
                                                    tags=["warning"], kind="held"):
            continue  # not delivered: try again next time
        for i, _ in found:
            safety.mark_alerted(state.db, i["key"], i["target"], kind)


async def run_automatic(state: Any, now: float | None = None) -> dict[str, Any] | None:
    """Start an automatic update job for whatever the policies and safety
    checks allow, and alert about what they hold. Returns the job, or None
    when there is nothing to do now."""
    if not state.writable or state.jobs is None or state.jobs.choosing:
        return None
    state.jobs.choosing = True  # an update check and the monitor may both ask
    try:
        return await _run_automatic(state, time.time() if now is None else now)
    finally:
        state.jobs.choosing = False


async def _run_automatic(state: Any, now: float) -> dict[str, Any] | None:
    window = get_window(state.db)
    open_now = window is None or in_window(window, now)
    await refresh(state, now)
    await _alert(state, now, open_now)
    if not open_now:
        log.debug("automatic updates wait for their window")
        return None
    if any(j.get("status") == "running" for j in state.db.list_jobs(20)):
        log.info("an update job is running; automatic updates wait for the next look")
        return None
    found = candidates(state, now)
    if not found:
        return None
    items = {i["key"]: i for i in pending(state)[0]}
    moved = await asyncio.to_thread(_moved, state, found, items)
    if moved:
        found = _whole_stacks(state, [f for f in found if f[0] not in moved])
        if state.updates is not None:
            state.updates.wake.set()  # look at what the tags point to now
        if not found:
            return None
    verdicts = review(state, list(items.values()), now)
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
    reasons = {k: verdicts[k]["text"] if verdicts[k]["state"] == "ready" else
               "Updated with its stack, which has a security fix." for k in keys if k in verdicts}
    job = state.jobs.start("update", keys, automatic=True, skipped=skipped, reasons=reasons)
    log.info("automatic update job %s: %d container(s), %d skipped", job["id"], len(keys), len(skipped))
    return job
