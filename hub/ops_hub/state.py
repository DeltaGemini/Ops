# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared state between the web app and the agent endpoint."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .db import Database
from .ntfy import Notifier
from .security import AdminPassword, LoginThrottle, Sessions, load_or_create_secret


@dataclass
class HubState:
    settings: Settings
    db: Database
    sessions: Sessions
    password: AdminPassword
    notifier: Notifier = field(default_factory=Notifier)
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    # node name → live WebSocket of its agent
    connections: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, settings: Settings, db: Database | None = None) -> "HubState":
        db = db or Database(settings.db_path)
        secret = load_or_create_secret(settings.data_dir / "session.key")
        return cls(
            settings=settings,
            db=db,
            sessions=Sessions(secret),
            password=AdminPassword(settings.admin_password_file),
            notifier=Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token_file),
        )

    def is_online(self, name: str, last_seen: float | None, now: float | None = None) -> bool:
        if name in self.connections:
            return True
        now = time.time() if now is None else now
        return last_seen is not None and now - last_seen < self.settings.offline_after
