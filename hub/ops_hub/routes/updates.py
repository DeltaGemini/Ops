# SPDX-License-Identifier: AGPL-3.0-or-later
"""Image updates: results, previews, update and rollback jobs, policies, stacks and container control."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..commands import (
    MAX_ITEMS,
    SELF_ROLLBACK_REASON,
    control_why_not,
    is_self_image,
    policy_fixed,
    policy_warning,
    split_key,
)
from ..dashboard import build_nodes, update_summary
from ..models import (
    ApplyBody,
    ControlBody,
    KeysBody,
    PolicyBody,
    RollbackBody,
    StackModeBody,
    WaitBody,
    WindowBody,
)
from ..policies import (
    auto_note,
    get_policies,
    get_window,
    highlights,
    pending,
    policy_for,
    review,
    set_policy,
    set_window,
)
from ..safety import get_wait, set_wait
from ..stacks import modes as stack_modes
from ..stacks import project_of, set_together, together
from ..state import HubState
from .deps import get_state, need, require_admin, require_writable

router = APIRouter()

def tag_change(container: dict[str, Any], update: dict[str, Any]) -> str | None:
    """Why ticking it would do nothing: only a newer tag is out, and Ops
    never changes a container's tag, so updating would pull the same image."""
    status = update.get("status")
    newer = update.get("major") if status == "major" else update.get("newer")
    if status not in ("newer", "major") or not newer:
        return None
    tag = update.get("tag") or str(container.get("image") or "").rsplit(":", 1)[-1]
    return (f"To move to {newer[0]}, change the tag {tag} to {newer[0]} in your deploy backend; "
            "Ops never changes a container's tag, so updating from here would pull the same image again.")


@router.get("/updates", tags=["updates"], dependencies=[Depends(need("updates"))])
def updates(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Every checked container with how its image compares with its
    registry, newest problems first, and the state of the checker."""
    nodes = build_nodes(state, with_widgets=False)
    policies = get_policies(state.db)
    modes = stack_modes(state.db)
    verdicts = review(state, pending(state, nodes)[0]) if state.writable else {}
    items = []
    for n in nodes:
        for c in n["containers"]:
            u = c.get("update")
            if u is None:
                continue
            policy = policy_for(policies, c["key"])
            items.append(
                {
                    "key": c["key"],
                    "node": n["name"],
                    "container": c.get("name"),
                    "service": (c.get("service") or {}).get("name"),
                    "icon": c.get("icon"),
                    "state": c.get("state"),
                    # Why Ops can't update this container now, or None.
                    "blocked": (state.commands.why_not(n["name"], c) if state.commands else "not available")
                    or tag_change(c, u),
                    # Whether that is for good (pinned by digest, not managed by
                    # the deploy backend) rather than for now (offline, standby).
                    "cannot_update": bool(state.commands and state.commands.cannot_update(c)),
                    "policy": policy,
                    # Why it must stay manual (Ops itself, a scanner), or None.
                    "policy_fixed": policy_fixed(c.get("image")),
                    # Why the policy won't update it by itself, or None.
                    "policy_note": auto_note(policy, c, u),
                    "policy_warning": policy_warning(c.get("image"), policy),
                    # Whether an automatic update waits, is held, or is urgent, and
                    # why; None when there is nothing to say.
                    "safety": {k: verdicts[c["key"]][k] for k in ("state", "text", "urgent")}
                    if c["key"] in verdicts else None,
                    # The compose stack it belongs to, and whether that stack's
                    # containers update together (the default).
                    "stack": project_of(c),
                    "stack_together": together(modes, n["name"], project_of(c)),
                    **u,
                }
            )
    order = {"update": 0, "untagged": 1, "newer": 2, "major": 3, "unknown": 4, "unchecked": 5, "current": 6}
    items.sort(key=lambda i: (order.get(i["status"], 9), i["node"], i["container"] or ""))
    window = get_window(state.db)
    return {"summary": update_summary(state, nodes), "items": items,
            "auto_window": {"start": window[0], "end": window[1]} if window else None,
            "auto_wait": get_wait(state.db)}


@router.get("/updates/notes", tags=["updates"], dependencies=[Depends(require_admin)])
def release_notes(key: str = Query(..., max_length=300), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Release notes for a container's image, from GitHub, newer than the
    version it runs when that is known. Fetched on request, cached an hour."""
    for n in build_nodes(state, with_widgets=False):
        for c in n["containers"]:
            if c["key"] == key:
                return state.release_notes.for_container(c, c.get("update"))
    raise HTTPException(status.HTTP_404_NOT_FOUND, "No such container")


def _containers(state: HubState) -> dict[str, dict[str, Any]]:
    return {c["key"]: c for n in build_nodes(state, with_widgets=False) for c in n["containers"]}


def _blocked(state: HubState, keys: list[str]) -> str | None:
    known = _containers(state)
    for k in keys:
        why = state.commands.why_not(split_key(k)[0], known.get(k))
        if why:
            return f"{known.get(k, {}).get('name') or k}: {why}"
    return None


def _known_keys(state: HubState, keys: list[str]) -> list[str]:
    known = _containers(state)
    out: list[str] = []
    for k in keys:
        if k not in known or split_key(k) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No such container: {k[:100]}")
        if k not in out:
            out.append(k)
    if not out:
        raise HTTPException(422, "Choose at least one container.")
    if len(out) > MAX_ITEMS:
        raise HTTPException(422, f"At most {MAX_ITEMS} containers at a time.")
    return out


@router.post(
    "/updates/preview",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def preview_updates(body: KeysBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Ask each node's executor what an update would run, without running
    it: the exact compose commands for the pull and the redeploy."""
    keys = _known_keys(state, body.keys)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    items, notable = await asyncio.gather(state.jobs.preview(keys), highlights(state, keys))
    # What to read before confirming: urgent fixes, new vulnerabilities, major
    # versions and breaking changes, most important first.
    return {"items": [{**i, "highlights": notable.get(i["key"], [])} for i in items]}


@router.post(
    "/updates/apply",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def apply_updates(body: ApplyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Update the chosen containers: pull, redeploy just that service, then
    wait for it to be healthy. Runs in the background; poll the job."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the preview first.")
    keys = _known_keys(state, body.keys)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    return state.jobs.start("update", keys, stop_on_failure=body.stop_on_failure)


@router.post(
    "/updates/rollback",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def rollback_update(body: RollbackBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Put a container back on the image it ran before its last update."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the rollback first.")
    keys = _known_keys(state, [body.key])
    if is_self_image(_containers(state)[keys[0]].get("image")):
        raise HTTPException(status.HTTP_409_CONFLICT, SELF_ROLLBACK_REASON)
    why = _blocked(state, keys)
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, why)
    return state.jobs.start("rollback", keys)


@router.post(
    "/containers/control",
    tags=["containers"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
async def control_container(body: ControlBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Start, stop or restart one container through its node's executor.
    Runs in the background as a job (see /updates/jobs); the executor
    refuses unless its config turns container control on."""
    if not body.confirm:
        raise HTTPException(422, f"Confirm the {body.action} first.")
    [key] = _known_keys(state, [body.key])
    container = _containers(state)[key]
    why = control_why_not(container.get("image"), body.action) or state.commands.can_send(split_key(key)[0])
    if why:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{container.get('name') or key}: {why}")
    return state.jobs.start(body.action, [key])


@router.put(
    "/updates/window",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_auto_window(body: WindowBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Hold automatic updates to these hours (hub local time; the end hour
    is excluded and may be past midnight, such as 23 to 2), or let them run
    any time with both left out."""
    if (body.start is None) != (body.end is None):
        raise HTTPException(422, "Give both a start and an end hour, or neither.")
    try:
        set_window(state.db, None if body.start is None else (body.start, body.end))  # type: ignore[arg-type]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    window = get_window(state.db)
    return {"auto_window": {"start": window[0], "end": window[1]} if window else None}


@router.put(
    "/updates/wait",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_auto_wait(body: WaitBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """How many days a new image waits before it is installed automatically
    (0 for no wait). Security fixes wait less."""
    set_wait(state.db, body.days)
    return {"auto_wait": get_wait(state.db)}


@router.put(
    "/updates/policy",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_update_policy(body: PolicyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Set a container's update policy: manual (the default), auto-patch or
    auto-all. Automatic updates run on the primary after each update check."""
    known = _containers(state)
    c = known.get(body.key)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No such container: {body.key[:100]}")
    fixed = policy_fixed(c.get("image"))
    if body.policy != "manual" and fixed:
        raise HTTPException(status.HTTP_409_CONFLICT, fixed)
    set_policy(state.db, body.key, body.policy)
    return {"key": body.key, "policy": body.policy, "policy_note": auto_note(body.policy, c, c.get("update")),
            "policy_warning": policy_warning(c.get("image"), body.policy)}


@router.put(
    "/updates/stack",
    tags=["updates"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def put_stack_mode(body: StackModeBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Whether a compose stack's containers update together as one group
    (the default) or one at a time."""
    known = any(n["name"] == body.node and any(project_of(c) == body.project for c in n["containers"])
                for n in build_nodes(state, with_widgets=False))
    if not known:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such stack")
    set_together(state.db, body.node, body.project, body.together)
    return {"node": body.node, "project": body.project, "together": body.together}


@router.get("/updates/jobs", tags=["updates"], dependencies=[Depends(require_admin)])
def update_jobs(limit: int = Query(20, ge=1, le=200), state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Recent update and rollback jobs, newest first."""
    return {"jobs": state.db.list_jobs(limit)}


@router.get("/updates/jobs/{job_id}", tags=["updates"], dependencies=[Depends(require_admin)])
def update_job(job_id: str, state: HubState = Depends(get_state)) -> dict[str, Any]:
    job = state.db.get_job(job_id[:64])
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such job")
    return job


@router.post(
    "/updates/check",
    tags=["updates"],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(need("updates")), Depends(require_writable)],
)
def check_updates(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Check now. Only the primary checks; a standby shows its results."""
    outcome = state.updates.request_check()
    if outcome == "too_soon":
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "A check was started less than a minute ago.")
    if state.commands is not None:
        state.commands.forget_unmanaged()
    return {"started": outcome == "started", "running": True}
