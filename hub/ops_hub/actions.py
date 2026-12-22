# SPDX-License-Identifier: AGPL-3.0-or-later
"""Named actions: buttons on the dashboard and in companion apps.

The first kind is Wake-on-LAN. A hub runs in a container on Docker's own
network, and Linux doesn't pass broadcasts from there onto the LAN, so the
hub asks a node's executor (host network) to send the packet: the signed,
audited `wake` command, with the MAC address and broadcast address set
here. Senders are tried in order; the first whose executor is online sends.

The other kinds shut a node down or reboot it: the signed, audited
`shutdown` and `reboot` commands, sent to that node's own executor, which
refuses them unless its config turns power control on. The same commands
can be sent from a node's tile (`power`); both are recorded with the runs.
A wake action may name the node it wakes, so that node's tile offers Wake
next to them (`wake_for`).

Actions are a setting, so a standby has them after a takeover. Only the
hub in control runs them, like every other command.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import time
from typing import Any

from .db import serialized

SETTING = "actions"
RUNS_SETTING = "action_runs"
MAX_ACTIONS = 50
MAX_RUNS = 50
WAKE_TIMEOUT = 20.0
POWER_TIMEOUT = 30.0
POWER_KINDS = ("shutdown", "reboot")

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


def parse_mac(value: str) -> str:
    m = value.strip().lower().replace("-", ":")
    if not _MAC.fullmatch(m) or m in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
        raise ValueError("not a MAC address (aa:bb:cc:dd:ee:ff)")
    return m


def check_broadcast(value: str) -> str:
    try:
        ip = ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise ValueError("broadcast must be an IPv4 address") from None
    if str(ip) != "255.255.255.255" and not ip.is_private:
        raise ValueError("broadcast must be 255.255.255.255 or a private address such as 192.168.0.255")
    return str(ip)


def list_actions(db: Any) -> list[dict[str, Any]]:
    raw = db.get_setting(SETTING) or []
    return [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []


def get_action(db: Any, action_id: str) -> dict[str, Any] | None:
    return next((a for a in list_actions(db) if a.get("id") == action_id), None)


def _slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "action"
    slug = base
    while slug in taken:
        slug = f"{base}-{secrets.token_hex(2)}"
    return slug


@serialized
def put_action(db: Any, body: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    items = list_actions(db)
    taken = {a["id"] for a in items}
    action_id = body.get("id")
    old = next((a for a in items if a["id"] == action_id), None) if action_id else None
    if action_id and old is None:
        raise KeyError(action_id)
    if old is None and len(items) >= MAX_ACTIONS:
        raise ValueError(f"at most {MAX_ACTIONS} actions")
    kind = body.get("kind", "wake")
    action = {
        "id": action_id or _slug(body["name"], taken),
        "name": body["name"],
        "kind": kind,
        "icon": body.get("icon") or None,
        "created_at": (old or {}).get("created_at", now),
        "updated_at": now,
    }
    if kind in POWER_KINDS:
        action["node"] = body["node"]
    else:
        action.update({"mac": body["mac"], "broadcast": body.get("broadcast") or "255.255.255.255",
                       "senders": list(dict.fromkeys(body["senders"])), "node": body.get("node") or None})
    items = [action if a["id"] == action["id"] else a for a in items] if old else items + [action]
    db.set_setting(SETTING, items)
    return action


@serialized
def delete_action(db: Any, action_id: str) -> bool:
    items = list_actions(db)
    kept = [a for a in items if a.get("id") != action_id]
    if len(kept) == len(items):
        return False
    db.set_setting(SETTING, kept)
    return True


def runs(db: Any) -> list[dict[str, Any]]:
    raw = db.get_setting(RUNS_SETTING) or []
    return raw if isinstance(raw, list) else []


@serialized
def _record(db: Any, entry: dict[str, Any]) -> None:
    db.set_setting(RUNS_SETTING, ([entry] + runs(db))[:MAX_RUNS])


def public(action: dict[str, Any], state: Any, full: bool = True) -> dict[str, Any]:
    """An action as the API shows it. Companion apps (full=False) don't get
    the MAC address or broadcast address: they only need to run it."""
    sender = available_sender(state, action)
    out = {"id": action["id"], "name": action["name"], "kind": action["kind"], "icon": action.get("icon"),
           "available": sender is not None, "why_not": None if sender else why_not(state, action)}
    out["node"] = action.get("node")  # companion apps may show which node
    if action["kind"] not in POWER_KINDS and full:
        out.update({"mac": action["mac"], "broadcast": action["broadcast"], "senders": action["senders"]})
    last = next((r for r in runs(state.db) if r.get("action") == action["id"]), None)
    out["last_run"] = last
    return out


def available_sender(state: Any, action: dict[str, Any]) -> str | None:
    bus = getattr(state, "commands", None)
    if bus is None:
        return None
    if action["kind"] in POWER_KINDS:
        node = action.get("node") or ""
        return node if power_why_not(state, node) is None else None
    return next((n for n in action.get("senders") or [] if bus.can_send(n) is None), None)


def why_not(state: Any, action: dict[str, Any]) -> str:
    bus = getattr(state, "commands", None)
    if bus is None:
        return "This hub can't sign commands"
    if action["kind"] in POWER_KINDS:
        return power_why_not(state, action.get("node") or "") or ""
    reasons = [bus.can_send(n) for n in action.get("senders") or []]
    reasons = [r for r in reasons if r]
    if reasons and all(r == reasons[0] for r in reasons) and "hub" in reasons[0]:
        return reasons[0]  # read-only hub: the same reason for every sender
    # The bus words its reasons for updates; only the first part fits here.
    short = [r.split(";")[0].split(", so ")[0] for r in reasons]
    return "; ".join(short) or "No sender set"


class ActionError(Exception):
    pass


async def run(state: Any, action_id: str, who: str) -> dict[str, Any]:
    """Run an action from the first sender that can send it."""
    from .commands import CommandError

    action = get_action(state.db, action_id)
    if action is None:
        raise KeyError(action_id)
    if not state.writable:
        raise ActionError(why_not(state, action))
    if action["kind"] in POWER_KINDS:
        return await power(state, action.get("node") or "", action["kind"], who, action=action)
    entry: dict[str, Any] = {"action": action_id, "name": action["name"], "kind": "wake", "at": time.time(), "by": who,
                             "node": None, "status": "failed", "error": None}
    tried: list[str] = []
    for node in action["senders"]:
        if state.commands.can_send(node) is not None:
            continue
        try:
            result = await state.commands.send(node, "wake", "", wake={"mac": action["mac"],
                                                                        "broadcast": action["broadcast"]},
                                               timeout=WAKE_TIMEOUT)
        except CommandError as exc:
            tried.append(f"{state.db.node_label(node)}: {exc}")
            continue
        entry["node"] = node
        if result.get("status") == "done":
            entry["status"] = "done"
            break
        tried.append(f"{state.db.node_label(node)}: {str(result.get('error') or result.get('status'))[:200]}")
    if entry["status"] != "done":
        entry["error"] = "; ".join(tried) or why_not(state, action)
    _record(state.db, entry)
    return entry


def wake_action(db: Any, node: str) -> dict[str, Any] | None:
    """The first wake action that names this node as the one it wakes."""
    return next((a for a in list_actions(db) if a.get("kind") == "wake" and a.get("node") == node), None)


def wake_for(state: Any, node: str, actions: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """What a node's tile needs to offer Wake: the action, and whether a
    sender can send it now. None when no wake action names the node."""
    items = list_actions(state.db) if actions is None else actions
    action = next((a for a in items if a.get("kind") == "wake" and a.get("node") == node), None)
    if action is None:
        return None
    sender = available_sender(state, action)
    return {"action": action["id"], "name": action["name"], "available": sender is not None,
            "why_not": None if sender else why_not(state, action)}


async def wake_node(state: Any, node: str, who: str) -> dict[str, Any]:
    """Wake a node with the wake action that names it."""
    action = wake_action(state.db, node)
    if action is None:
        raise ActionError(f"No Wake-on-LAN action wakes {state.db.node_label(node)}. Add one on the Actions page "
                          f"and choose {state.db.node_label(node)} as the node it wakes.")
    return await run(state, action["id"], who)


def power_why_not(state: Any, node: str) -> str | None:
    """Why this node can't be shut down or rebooted from here now, or None.
    Whether its executor allows it is only known by asking: it refuses
    unless its config turns power control on."""
    bus = getattr(state, "commands", None)
    if bus is None:
        return "This hub can't sign commands"
    if not state.writable:
        return bus.can_send(node)
    row = next((n for n in state.db.list_nodes() if n.name == node), None)
    if row is None:
        return f"No node called {node}"
    if node not in state.connections:
        if state.is_online(node, row.last_seen):
            return f"{state.db.node_label(node)}'s agent isn't connected to this hub right now; try again in a minute"
        return f"{state.db.node_label(node)} is offline"
    info = row.agent_info or {}
    if not info.get("executor"):
        return f"No executor on {state.db.node_label(node)}, so Ops can't shut it down or reboot it (see the executor in the deploy guide)"
    return bus.can_send(node)


async def power(state: Any, node: str, command: str, who: str,
                action: dict[str, Any] | None = None) -> dict[str, Any]:
    """Shut a node down or reboot it through its executor, and record it
    with the action runs. Raises ActionError when it can't be sent."""
    from .commands import CommandError

    if command not in POWER_KINDS:
        raise ValueError(command)
    why = power_why_not(state, node)
    if why:
        raise ActionError(why)
    verb = "Shut down" if command == "shutdown" else "Reboot"
    entry: dict[str, Any] = {"action": action["id"] if action else None,
                             "name": action["name"] if action else f"{verb} {state.db.node_label(node)}",
                             "kind": command, "at": time.time(), "by": who, "node": node,
                             "status": "failed", "error": None}
    try:
        result = await state.commands.send(node, command, "", timeout=POWER_TIMEOUT)
    except CommandError as exc:
        entry["error"] = str(exc)
    else:
        entry["status"] = "done" if result.get("status") == "done" else str(result.get("status") or "failed")
        entry["error"] = None if entry["status"] == "done" else str(result.get("error") or "")[:300]
        entry["note"] = result.get("note")
    _record(state.db, entry)
    notifier = getattr(state, "notifier", None)
    if entry["status"] == "done" and notifier is not None and notifier.configured:
        doing = "shutting down" if command == "shutdown" else "rebooting"
        await notifier.send(f"{state.db.node_label(node)} is {doing}", f"{verb} sent from Ops by {who}.", tags=["electric_plug"], kind="power")
    return entry
