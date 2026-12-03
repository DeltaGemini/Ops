# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared state between the web app and the agent endpoint."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .db import Database
from .ntfy import Notifier
from .secretbox import SecretBox
from .security import AdminPassword, LoginThrottle, Sessions, load_or_create_secret


@dataclass
class HubState:
    settings: Settings
    db: Database
    sessions: Sessions
    password: AdminPassword
    notifier: Notifier = field(default_factory=Notifier)
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    secrets: SecretBox | None = None
    # node name → live WebSocket of its agent
    connections: dict[str, Any] = field(default_factory=dict)
    widgets: Any = None  # WidgetPoller, set in create()
    # Standby only: the task that checks in with the primary and copies its
    # setup.
    replicator: Any = None
    # Primary only: the image update checker.
    updates: Any = None
    release_notes: Any = None
    # Signed commands to executors, and the update jobs built from them.
    commands: Any = None
    jobs: Any = None

    @classmethod
    def create(cls, settings: Settings, db: Database | None = None) -> "HubState":
        db = db or Database(settings.db_path)
        secret = load_or_create_secret(settings.data_dir / "session.key")
        state = cls(
            settings=settings,
            db=db,
            sessions=Sessions(secret),
            password=AdminPassword(settings.admin_password_file),
            notifier=Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token_file),
            # An explicitly configured key file must exist; the default one is
            # created on first start.
            secrets=SecretBox(settings.secret_key_path, create=settings.secret_key_file is None),
        )
        from .widgets import WidgetPoller

        state.widgets = WidgetPoller(state)
        from .commands import setup as setup_commands
        from .releases import ReleaseNotes

        setup_commands(state)

        state.release_notes = ReleaseNotes()
        if settings.role == "standby":
            from .replication import Replicator

            state.replicator = Replicator(state)
        else:
            from .updates import UpdateChecker

            state.updates = UpdateChecker(state)
        return state

    def is_online(self, name: str, last_seen: float | None, now: float | None = None) -> bool:
        if name in self.connections:
            return True
        now = time.time() if now is None else now
        limit = self.settings.offline_after
        return last_seen is not None and now - last_seen < limit
