# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hub's database backups: list, make one now, download."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse

from ..backups import path_of
from ..state import HubState
from .deps import get_state, require_admin

router = APIRouter()


@router.get("/backups", tags=["backups"], dependencies=[Depends(require_admin)])
def list_(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """This hub's own database copies, newest first."""
    return state.backups.status()


@router.post("/backups", tags=["backups"], dependencies=[Depends(require_admin)])
async def make(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Make today's copy now (replacing an earlier one from today). Copies
    this hub's own database, so a standby may too."""
    if state.backups.keep <= 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Backups are off on this hub (OPS_BACKUP_KEEP=0).")
    if await asyncio.to_thread(state.backups.run) is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"Backup failed: {state.backups.error}")
    return state.backups.status()


@router.get("/backups/{name}", tags=["backups"], dependencies=[Depends(require_admin)])
def download(name: str, state: HubState = Depends(get_state)) -> FileResponse:
    p = path_of(state.settings.data_dir, name)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such backup")
    return FileResponse(p, media_type="application/vnd.sqlite3", filename=name,
                        headers={"Cache-Control": "no-store"})
