# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which hub is in control: take over and hand back."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from ..models import (
    ConfirmBody,
)
from .. import control
from ..state import HubState
from .deps import get_state, require_admin

router = APIRouter()

@router.get("/control", tags=["control"], dependencies=[Depends(require_admin)])
def get_control(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Which hub is in control, its term, and any takeover."""
    return control.status(state)


async def _control_alert(state: HubState, title: str, message: str) -> None:
    if state.notifier.configured:
        await state.notifier.send(title, message, priority="high", tags=["arrows_counterclockwise"],
                                    kind="control")


@router.post("/control/take-over", tags=["control"], dependencies=[Depends(require_admin)])
async def take_over(body: ConfirmBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """On the standby: take control. Raises the term, so executors refuse
    the primary's commands from now on, until control is handed back."""
    if not body.confirm:
        raise HTTPException(422, "Confirm the takeover first.")
    try:
        data = control.take_over(state)
    except control.ControlError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await _control_alert(
        state, f"{state.settings.hub_name} took over",
        f"{state.settings.hub_name} is in control (term {data['term']}). {data['other']} is read-only "
        "until control is handed back on it.",
    )
    return control.status(state)


@router.post("/control/hand-back", tags=["control"], dependencies=[Depends(require_admin)])
async def hand_back(body: ConfirmBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """On the primary, after a takeover: take control back. The standby
    returns to standby at its next check-in."""
    if not body.confirm:
        raise HTTPException(422, "Confirm first.")
    try:
        data = control.hand_back(state)
    except control.ControlError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await _control_alert(
        state, f"{state.settings.hub_name} is in control again",
        f"Control handed back to {state.settings.hub_name} (term {data['term']}); "
        f"{data.get('other') or 'the standby'} returns to standby.",
    )
    return control.status(state)
