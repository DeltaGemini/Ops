# SPDX-License-Identifier: AGPL-3.0-or-later
"""Layout, widgets, background image, uploaded icons and themes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from ..dashboard import saved_layout
from ..models import (
    OpacityBody,
    Layout,
    DensityBody,
    ThemeBody,
    WidgetConfigBody,
)
from .. import background
from ..state import HubState
from ..themes import list_themes
from .deps import get_state, require_admin, require_writable

router = APIRouter()

@router.get("/widgets/types", tags=["widgets"], dependencies=[Depends(require_admin)])
def widget_types() -> list[dict[str, Any]]:
    """Services with richer widgets, and the credentials each one needs."""
    from ..widgets import describe_types

    return describe_types()


@router.put("/widgets/config", tags=["widgets"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def put_widget_config(body: WidgetConfigBody, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Store a tile's widget credentials, encrypted. They are never returned."""
    if not body.item.startswith("container:"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Widgets belong to container tiles.")
    existing = state.db.widget_configs().get(body.item) or {}
    creds = (state.secrets.open(existing["secret"]) if existing.get("secret") else None) or {}
    for field in ("api_key", "username", "password"):
        value = getattr(body, field)
        if value is None:
            continue
        if value.strip():
            creds[field] = value.strip()
        else:
            creds.pop(field, None)
    state.db.set_widget_config(body.item, body.url, state.secrets.seal(creds) if creds else None, body.insecure_tls)
    await state.widgets.poll_once(only=body.item)
    return {"ok": True, "configured": bool(creds), "widget": state.widgets.cache.get(body.item)}


@router.delete("/widgets/config", tags=["widgets"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_widget_config(item: str = Query(..., max_length=300), state: HubState = Depends(get_state)) -> dict[str, bool]:
    """Forget a tile's widget credentials and settings."""
    state.widgets.cache.pop(item, None)
    return {"ok": state.db.delete_widget_config(item)}


@router.get("/layout", tags=["layout"], dependencies=[Depends(require_admin)])
def get_layout(state: HubState = Depends(get_state)) -> dict[str, Any]:
    return saved_layout(state)


@router.put("/layout", tags=["layout"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_layout(body: Layout, state: HubState = Depends(get_state)) -> dict[str, Any]:
    layout = body.model_dump(exclude_none=True)
    state.db.set_setting("layout", layout)
    return layout


@router.get("/background", tags=["theme"], dependencies=[Depends(require_admin)])
def get_background(state: HubState = Depends(get_state)) -> Response:
    """The dashboard's background image. Its address carries its version, so
    browsers may keep it."""
    found = background.load(state.db)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No background image")
    data, mime, version = found
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": f'"{version}"',
        "X-Content-Type-Options": "nosniff",
    })


@router.put("/background", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def put_background(request: Request, state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Upload the background image: the raw PNG, JPEG or WebP file as the
    request body, at most 3 MB."""
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > background.MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The image is larger than 3 MB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > background.MAX_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The image is larger than 3 MB.")
    try:
        stored = background.store(state.db, bytes(data))
    except background.BadImage as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from None
    return {**stored, "opacity": background.opacity(state.db)}


@router.delete("/background", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_background(state: HubState = Depends(get_state)) -> dict[str, bool]:
    state.db.set_setting(background.IMAGE_SETTING, None)
    return {"ok": True}


@router.put("/background/opacity", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_background_opacity(body: OpacityBody, state: HubState = Depends(get_state)) -> dict[str, float]:
    state.db.set_setting(background.OPACITY_SETTING, body.opacity)
    return {"opacity": body.opacity}


@router.get("/icons/uploaded", tags=["layout"], dependencies=[Depends(require_admin)])
def list_uploaded_icons(state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Icons uploaded to this hub (names and sizes, not the images)."""
    from .. import uploaded_icons

    return {"icons": uploaded_icons.listing(state.db), "max_bytes": uploaded_icons.MAX_BYTES}


@router.post("/icons/uploaded", tags=["layout"], dependencies=[Depends(require_admin), Depends(require_writable)])
async def upload_icon(request: Request, name: str | None = Query(None, max_length=120),
                      state: HubState = Depends(get_state)) -> dict[str, Any]:
    """Upload an icon: the raw PNG or WebP file as the request body, at most
    256 KB. Answers with its icon name (`up-…`) for tiles and links."""
    from .. import uploaded_icons

    limit = uploaded_icons.MAX_BYTES
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The icon is larger than 256 KB.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The icon is larger than 256 KB.")
    try:
        return uploaded_icons.store(state.db, bytes(data), name)
    except uploaded_icons.BadIcon as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from None


@router.get("/icons/uploaded/{icon_id}", tags=["layout"], dependencies=[Depends(require_admin)])
def get_uploaded_icon(icon_id: str, state: HubState = Depends(get_state)) -> Response:
    from .. import uploaded_icons

    found = uploaded_icons.load(state.db, icon_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such icon")
    data, mime = found
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    })


@router.delete("/icons/uploaded/{icon_id}", tags=["layout"],
               dependencies=[Depends(require_admin), Depends(require_writable)])
def delete_uploaded_icon(icon_id: str, state: HubState = Depends(get_state)) -> dict[str, bool]:
    from .. import uploaded_icons

    if not uploaded_icons.remove(state.db, icon_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such icon")
    return {"ok": True}


@router.get("/themes", tags=["theme"], dependencies=[Depends(require_admin)])
def themes(state: HubState = Depends(get_state)) -> list[dict[str, Any]]:
    return list_themes(state.settings.themes_dir)


@router.put("/theme", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_theme(body: ThemeBody, state: HubState = Depends(get_state)) -> dict[str, str]:
    if body.theme not in {t["id"] for t in list_themes(state.settings.themes_dir)}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such theme")
    state.db.set_setting("theme", body.theme)
    return {"theme": body.theme}


@router.put("/density", tags=["theme"], dependencies=[Depends(require_admin), Depends(require_writable)])
def put_density(body: DensityBody, state: HubState = Depends(get_state)) -> dict[str, str]:
    """How tightly tiles are packed: "auto" leaves it to the theme."""
    state.db.set_setting("density", body.density)
    return {"density": body.density}
