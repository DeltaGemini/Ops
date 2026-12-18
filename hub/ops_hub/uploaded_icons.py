# SPDX-License-Identifier: AGPL-3.0-or-later
"""Icons the owner uploads, for tiles whose icon isn't in the icon sets.

Kept in the hub's database, so they travel to the standby with the rest of
the setup. Only PNG and WebP are accepted, checked by their first bytes: no
SVG, which can carry scripts. Each icon is known by `up-` and the start of
its SHA-256, so its address never changes and browsers may keep it.
"""

from __future__ import annotations

import base64
import hashlib
import re
import time
from typing import Any

from .db import serialized

SETTING = "uploaded_icons"
MAX_BYTES = 256 * 1024
MAX_TOTAL = 3 * 1024 * 1024
MAX_ICONS = 100
PREFIX = "up-"
_ID = re.compile(r"^[a-f0-9]{12}$")
_NAME = re.compile(r"[^A-Za-z0-9 ._()-]+")


class BadIcon(ValueError):
    pass


def sniff(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise BadIcon("Use a PNG or WebP image.")


def _all(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.get_setting(SETTING)
    return raw if isinstance(raw, dict) else {}


def listing(db: Any) -> list[dict[str, Any]]:
    """Every uploaded icon, without the image itself."""
    out = [{"ref": PREFIX + i, "name": v.get("name") or i, "mime": v.get("mime"), "bytes": v.get("bytes", 0),
            "added_at": v.get("added_at")} for i, v in _all(db).items()]
    return sorted(out, key=lambda x: (str(x["name"]).lower(), x["ref"]))


@serialized
def store(db: Any, data: bytes, name: str | None) -> dict[str, Any]:
    if not data:
        raise BadIcon("The file is empty.")
    if len(data) > MAX_BYTES:
        raise BadIcon(f"The icon is larger than {MAX_BYTES // 1024} KB. Icons show at most 64 pixels across, "
                      "so 256 pixels is plenty.")
    mime = sniff(data)
    icons = _all(db)
    icon_id = hashlib.sha256(data).hexdigest()[:12]
    clean = (_NAME.sub("", (name or "").rsplit(".", 1)[0]).strip() or icon_id)[:60]
    if icon_id not in icons:
        if len(icons) >= MAX_ICONS:
            raise BadIcon(f"There are already {MAX_ICONS} uploaded icons; remove some first.")
        if sum(int(v.get("bytes", 0)) for v in icons.values()) + len(data) > MAX_TOTAL:
            raise BadIcon(f"Uploaded icons may take {MAX_TOTAL // (1024 * 1024)} MB in all; remove some first.")
    icons[icon_id] = {"name": clean, "mime": mime, "bytes": len(data), "added_at": time.time(),
                      "data": base64.b64encode(data).decode()}
    db.set_setting(SETTING, icons)
    return {"ref": PREFIX + icon_id, "name": clean, "mime": mime, "bytes": len(data)}


def load(db: Any, icon_id: str) -> tuple[bytes, str] | None:
    if not _ID.match(icon_id):
        return None
    raw = _all(db).get(icon_id)
    if not raw:
        return None
    try:
        data = base64.b64decode(raw["data"], validate=True)
        return data, sniff(data)
    except (KeyError, ValueError, BadIcon):
        return None


@serialized
def remove(db: Any, icon_id: str) -> bool:
    icons = _all(db)
    if icons.pop(icon_id, None) is None:
        return False
    db.set_setting(SETTING, icons)
    return True
