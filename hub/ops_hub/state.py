# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared state between the web app and the agent endpoint."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .db import Database
from .ntfy import KINDS_SETTING, Notifier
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
    # The image update checker; it checks only while this hub is in control.
    updates: Any = None
    release_notes: Any = None
    # Signed commands to executors, and the update jobs built from them.
    commands: Any = None
    jobs: Any = None
    # Image scans by the scanner worker.
    scans: Any = None
    # Host reports from the executors.
    hostchecks: Any = None
    # Tailscale device checks.
    tailscale: Any = None
    # Device tokens: last-used bookkeeping.
    tokens: Any = None
    # Open event streams.
    streams: Any = None
    # Live tiles: quick readings while a dashboard is open.
    live: Any = None
    # Image lists and log tails read from agents on request.
    reads: Any = None
    # Whether each container's web address answers.
    services: Any = None
    # Nightly copies of ops.db.
    backups: Any = None
    # {node: {mount: days until full}}, worked out hourly by the monitor.
    forecasts: dict[str, dict[str, float]] = field(default_factory=dict)
    # build_nodes(): each node's containers, until its snapshot, address or
    # the settings change.
    node_cache: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, settings: Settings, db: Database | None = None) -> HubState:
        db = db or Database(settings.db_path)
        secret = load_or_create_secret(settings.data_dir / "session.key")
        password = AdminPassword(settings.admin_password_file)
        state = cls(
            settings=settings,
            db=db,
            sessions=Sessions(secret, store=settings.data_dir / "sessions.json", password=password.current),
            password=password,
            notifier=Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token_file,
                              choices=lambda: db.get_setting(KINDS_SETTING)),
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
        from .updates import UpdateChecker

        state.updates = UpdateChecker(state)
        from .scans import Scans

        state.scans = Scans(state)
        from .hostcheck import HostChecks

        state.hostchecks = HostChecks(state)
        from .tailscale import TailscaleCheck

        state.tailscale = TailscaleCheck(state)
        from .companion import Streams
        from .tokens import TokenCache

        state.tokens = TokenCache()
        state.streams = Streams()
        from .live import Live

        state.live = Live(state, every=settings.live_interval)
        from .ondemand import Reads

        state.reads = Reads(state)
        from .servicecheck import ServiceChecks

        state.services = ServiceChecks(state, enabled=settings.service_checks)
        from .backups import Backups

        state.backups = Backups(state, keep=settings.backup_keep, hour=settings.backup_hour)
        return state

    @property
    def role(self) -> str:
        """The role this hub acts in now: its configured role, unless a
        takeover changed it (see control.py)."""
        from .control import acting_role

        return acting_role(self.settings.role, self.db)

    @property
    def writable(self) -> bool:
        """Whether this hub is in control: it makes changes and sends commands."""
        return self.role == "primary"

    def is_online(self, name: str, last_seen: float | None, now: float | None = None) -> bool:
        if name in self.connections:
            return True
        now = time.time() if now is None else now
        limit = self.settings.offline_after
        return last_seen is not None and now - last_seen < limit
