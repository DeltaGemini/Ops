# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compose stacks: containers that update together.

Containers started from one compose project on one node form a stack. By
default an update job updates a stack's containers as one group: every image is pulled before anything restarts, the group is redeployed
in the stack's start order and health-checked together, and if any of
them fails the whole group goes back to its previous images. The owner
can set a stack to update its containers one at a time instead.

Everything here comes from the labels Docker Compose puts on each
container; Ops never reads or writes compose files.
"""

from __future__ import annotations

from typing import Any

from .db import serialized

SETTING = "stack_modes"
SEPARATE = "separate"

PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
DEPENDS_LABEL = "com.docker.compose.depends_on"


def project_of(container: dict[str, Any] | None) -> str | None:
    labels = (container or {}).get("labels") or {}
    project = labels.get(PROJECT_LABEL)
    return str(project) if project else None


def stack_key(node: str, project: str) -> str:
    return f"{node}/{project}"


def modes(db: Any) -> dict[str, str]:
    value = db.get_setting(SETTING)
    return value if isinstance(value, dict) else {}


def together(db_or_modes: Any, node: str, project: str | None) -> bool:
    """Whether a stack's containers update as one group (the default)."""
    if not project:
        return False
    m = db_or_modes if isinstance(db_or_modes, dict) else modes(db_or_modes)
    return m.get(stack_key(node, project)) != SEPARATE


@serialized
def set_together(db: Any, node: str, project: str, on: bool) -> None:
    m = dict(modes(db))
    key = stack_key(node, project)
    if on:
        m.pop(key, None)
    else:
        m[key] = SEPARATE
    db.set_setting(SETTING, m)


def depends_on(container: dict[str, Any] | None) -> set[str]:
    """Service names this container waits for, from Compose's label
    ("db:service_started:false,redis:service_healthy:false")."""
    labels = (container or {}).get("labels") or {}
    raw = str(labels.get(DEPENDS_LABEL) or "")
    return {part.split(":", 1)[0].strip() for part in raw.split(",") if part.strip()}


def start_order(members: list[tuple[Any, dict[str, Any] | None]]) -> list[Any]:
    """Order a stack's members (item, container) so each comes after the
    services it depends on; ties and cycles keep the given order."""
    service = {id(item): ((c or {}).get("labels") or {}).get(SERVICE_LABEL) for item, c in members}
    needs = {id(item): depends_on(c) for item, c in members}
    left = [item for item, _ in members]
    out: list[Any] = []
    while left:
        waiting = {service[id(i)] for i in left}
        ready = next((i for i in left if not (needs[id(i)] & (waiting - {service[id(i)]}))), left[0])
        left.remove(ready)
        out.append(ready)
    return out
