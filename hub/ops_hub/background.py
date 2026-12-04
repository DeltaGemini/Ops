# SPDX-License-Identifier: AGPL-3.0-or-later
"""An optional background image for the dashboard, uploaded by the owner.

The image is kept in the hub's database, so it travels to the standby with
the rest of the setup. Only PNG, JPEG and WebP are accepted, checked by
their first bytes rather than by what the browser claims: no SVG, which can
carry scripts.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

IMAGE_SETTING = "background_image"
OPACITY_SETTING = "background_opacity"
MAX_BYTES = 3 * 1024 * 1024
DEFAULT_OPACITY = 0.25


class BadImage(ValueError):
    pass


def sniff(data: bytes) -> str:
    """The image's type from its first bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise BadImage("Use a PNG, JPEG or WebP image.")


def store(db: Any, data: bytes) -> dict[str, Any]:
    if not data:
        raise BadImage("The file is empty.")
    if len(data) > MAX_BYTES:
        raise BadImage(f"The image is larger than {MAX_BYTES // (1024 * 1024)} MB. Make it smaller (a WebP of "
                       "1920 pixels across is plenty).")
    mime = sniff(data)
    version = hashlib.sha256(data).hexdigest()[:16]
    db.set_setting(IMAGE_SETTING, {"mime": mime, "version": version, "data": base64.b64encode(data).decode()})
    return {"version": version, "mime": mime, "bytes": len(data)}


def load(db: Any) -> tuple[bytes, str, str] | None:
    """(image bytes, type, version), or None."""
    raw = db.get_setting(IMAGE_SETTING)
    if not isinstance(raw, dict) or not raw.get("data"):
        return None
    try:
        data = base64.b64decode(raw["data"], validate=True)
        return data, sniff(data), str(raw.get("version") or "")
    except (ValueError, BadImage):
        return None


def opacity(db: Any) -> float:
    value = db.get_setting(OPACITY_SETTING)
    return float(value) if isinstance(value, (int, float)) and 0 <= value <= 1 else DEFAULT_OPACITY


def summary(db: Any) -> dict[str, Any] | None:
    """What the dashboard needs: the image's version (for its address) and
    how strongly it shows. Never the image itself."""
    raw = db.get_setting(IMAGE_SETTING)
    if not isinstance(raw, dict) or not raw.get("version"):
        return None
    return {"version": raw["version"], "opacity": opacity(db)}
