# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security findings, accepting them, and the vulnerability report."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from ..models import (
    AcceptBody,
    AcceptManyBody,
)
from .. import audit
from ..state import HubState
from .deps import get_state, require_admin, require_writable

router = APIRouter()

@router.get("/security/findings", tags=["security"], dependencies=[Depends(require_admin)])
def security_findings(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Security findings, worst first, accepted ones last, with counts."""
    items = audit.findings(state)
    scanner = state.scans.status() if state.scans is not None else None
    from ..hostcheck import status as host_status
    from ..tailscale import status as tailscale_status

    return {"summary": audit.summary(items), "items": items, "scanner": scanner, "hosts": host_status(state.db),
            "tailscale": tailscale_status(state), "trend": audit.trend(state.db)}


@router.get("/security/vulnerabilities.txt", tags=["security"], dependencies=[Depends(require_admin)])
def vulnerabilities_report(view: bool = Query(False), state: HubState = Depends(get_state)) -> Response:
    """Every scanned image's vulnerabilities as plain text: a file to save,
    or with ?view=true shown in the browser."""
    from .. import vulnreport

    how = "inline" if view else "attachment"
    return Response(vulnreport.report(state), media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'{how}; filename="{vulnreport.filename()}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.put(
    "/security/accept",
    tags=["security"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def accept_finding(body: AcceptBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Accept a finding (it stays listed but stops alerting), or undo that."""
    if body.accepted and not any(f["id"] == body.id for f in audit.findings(state)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such finding")
    audit.set_accepted(state.db, body.id, body.accepted, reason=body.reason, days=body.days)
    return {"id": body.id, "accepted": body.accepted}


@router.put(
    "/security/accept-many",
    tags=["security"],
    dependencies=[Depends(require_admin), Depends(require_writable)],
)
def accept_findings(body: AcceptManyBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Accept several findings at once (for example every finding of one
    type), or undo that. Ids that are no longer found are skipped when
    accepting."""
    ids = list(dict.fromkeys(body.ids))
    if body.accepted:
        current = {f["id"] for f in audit.findings(state)}
        ids = [i for i in ids if i in current]
    audit.set_accepted_many(state.db, ids, body.accepted, reason=body.reason, days=body.days)
    return {"ids": ids, "accepted": body.accepted}
