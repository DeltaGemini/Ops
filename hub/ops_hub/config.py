# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hub settings, read from environment variables.

Secrets are never read from variables, only from files named by *_FILE
variables.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROLES = ("primary", "standby")


class ConfigError(ValueError):
    pass


def _listen(value: str, name: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit():
        raise ConfigError(f"{name} must look like HOST:PORT, got {value!r}")
    return host or "0.0.0.0", int(port)


@dataclass(frozen=True)
class Settings:
    role: str = "primary"
    hub_name: str = "hub"
    web_listen: tuple[str, int] = ("0.0.0.0", 8080)
    agent_listen: tuple[str, int] = ("0.0.0.0", 8443)
    data_dir: Path = Path("/data")
    web_dir: Path | None = None
    themes_dir: Path | None = None
    admin_password_file: Path | None = None
    offline_after: float = 60.0
    agent_interval: int = 10
    ntfy_url: str | None = None
    ntfy_topic: str | None = None
    ntfy_token_file: Path | None = None
    secret_key_file: Path | None = None

    @property
    def secret_key_path(self) -> Path:
        return self.secret_key_file or self.data_dir / "widget-secrets.key"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ops.db"

    @property
    def writable(self) -> bool:
        return self.role == "primary"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        role = env.get("OPS_HUB_ROLE", "primary").strip().lower()
        if role not in ROLES:
            raise ConfigError(f"OPS_HUB_ROLE must be one of {ROLES}, got {role!r}")

        def path(name: str) -> Path | None:
            value = env.get(name, "").strip()
            return Path(value) if value else None

        return cls(
            role=role,
            hub_name=env.get("OPS_HUB_NAME", "hub").strip() or "hub",
            web_listen=_listen(env.get("OPS_HUB_LISTEN", "0.0.0.0:8080"), "OPS_HUB_LISTEN"),
            agent_listen=_listen(env.get("OPS_AGENT_LISTEN", "0.0.0.0:8443"), "OPS_AGENT_LISTEN"),
            data_dir=path("OPS_DATA_DIR") or Path("/data"),
            web_dir=path("OPS_WEB_DIR"),
            themes_dir=path("OPS_THEMES_DIR"),
            admin_password_file=path("OPS_ADMIN_PASSWORD_FILE"),
            offline_after=float(env.get("OPS_OFFLINE_AFTER", "60")),
            agent_interval=int(env.get("OPS_AGENT_INTERVAL", "10")),
            ntfy_url=_ntfy_url(env.get("OPS_NTFY_URL", "")),
            ntfy_topic=env.get("OPS_NTFY_TOPIC", "").strip() or None,
            ntfy_token_file=path("OPS_NTFY_TOKEN_FILE"),
            secret_key_file=path("OPS_SECRET_KEY_FILE"),
        )


def _ntfy_url(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"OPS_NTFY_URL must start with http:// or https://, got {value!r}")
    return value.rstrip("/")
