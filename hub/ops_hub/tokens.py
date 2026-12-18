# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device tokens for companion apps.

Each phone (or other client) gets its own token, made in the web UI and
shown once. Only its SHA-256 hash is stored. A token has scopes:

- `read`: the status summary, the event stream and the list of actions;
- `actions`: run named actions;
- `updates`: read the image update list and start a check.

Tokens are a setting, so a standby accepts them too (read-only: it runs
nothing). When a token was last used is kept per hub, outside the copied
setup. Tokens are never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from .db import serialized

SETTING = "device_tokens"
PREFIX = "opsd_"
SCOPES = ("read", "actions", "updates")
MAX_TOKENS = 50
USED_EVERY = 60.0  # seconds between "last used" writes per token


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def list_tokens(db: Any) -> list[dict[str, Any]]:
    raw = db.get_setting(SETTING) or []
    return [t for t in raw if isinstance(t, dict)] if isinstance(raw, list) else []


def public(db: Any, t: dict[str, Any]) -> dict[str, Any]:
    used = db.get_meta(f"token_used:{t['id']}")
    return {"id": t["id"], "name": t["name"], "scopes": t["scopes"], "created_at": t["created_at"],
            "hint": t.get("hint"), "last_used_at": float(used) if used else None}


@serialized
def create(db: Any, name: str, scopes: list[str], now: float | None = None) -> tuple[dict[str, Any], str]:
    now = time.time() if now is None else now
    items = list_tokens(db)
    if len(items) >= MAX_TOKENS:
        raise ValueError(f"at most {MAX_TOKENS} device tokens")
    scopes = [s for s in SCOPES if s in scopes]
    if not scopes:
        raise ValueError("choose at least one scope")
    token = PREFIX + secrets.token_urlsafe(32)
    record = {"id": secrets.token_hex(6), "name": name, "scopes": scopes, "hash": _hash(token),
              "created_at": now, "hint": token[-4:]}
    db.set_setting(SETTING, items + [record])
    return record, token


@serialized
def revoke(db: Any, token_id: str) -> bool:
    items = list_tokens(db)
    kept = [t for t in items if t.get("id") != token_id]
    if len(kept) == len(items):
        return False
    db.set_setting(SETTING, kept)
    return True


class TokenCache:
    """Looks tokens up by hash and notes when each was last used."""

    def __init__(self) -> None:
        self.used: dict[str, float] = {}

    def verify(self, db: Any, token: str | None, now: float | None = None) -> dict[str, Any] | None:
        if not token or not token.startswith(PREFIX) or len(token) > 200:
            return None
        h = _hash(token)
        match = None
        for t in list_tokens(db):
            if hmac.compare_digest(str(t.get("hash", "")), h):
                match = t
        if match is None:
            return None
        now = time.time() if now is None else now
        if now - self.used.get(match["id"], 0) >= USED_EVERY:
            self.used[match["id"]] = now
            db.set_meta(f"token_used:{match['id']}", str(round(now)))
        return match
