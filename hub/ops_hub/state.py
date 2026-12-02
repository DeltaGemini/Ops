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
    # Standby only: what agents told this hub directly, kept apart from the
    # copy of the primary's database, and the task that makes that copy.
    local: Database | None = None
    replicator: Any = None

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
        if settings.role == "standby":
            from .replication import Replicator, remove_stale_parts

            remove_stale_parts(settings.data_dir)
            state.local = Database(settings.local_db_path)
            state.replicator = Replicator(state)
        return state

    def writers(self, node: str) -> list[Database]:
        """Databases that record what a node's agent reports: the served one,
        plus on a standby the local one, which survives each fresh copy."""
        if self.local is None:
            return [self.db]
        self.local.ensure_node(node)
        return [self.db, self.local]

    def is_online(self, name: str, last_seen: float | None, now: float | None = None) -> bool:
        if name in self.connections:
            return True
        now = time.time() if now is None else now
        limit = self.settings.offline_after
        if self.replicator is not None:
            # A standby's copy of last_seen can be one copy interval old.
            limit += self.settings.replica_interval
        return last_seen is not None and now - last_seen < limit
