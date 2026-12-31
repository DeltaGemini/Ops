# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hub settings, read from environment variables.

Secrets are never read from variables, only from files named by *_FILE
variables.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import guard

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
    # Owner's own favicon and app icons, replacing the built-in ones.
    app_icons_dir: Path | None = None
    # Where the browser loads tile icons from; None: no icons, letters only.
    icon_cdn: str | None = "https://cdn.jsdelivr.net"
    admin_password_file: Path | None = None
    offline_after: float = 60.0
    agent_interval: int = 10
    # Seconds between live readings while a dashboard is open; 0 turns live tiles off.
    live_interval: float = 2.0
    ntfy_url: str | None = None
    ntfy_topic: str | None = None
    ntfy_token_file: Path | None = None
    secret_key_file: Path | None = None
    # Standby only: where to copy the primary's database from.
    primary_url: str | None = None
    primary_fingerprint: str | None = None
    peer_key_file: Path | None = None
    # Standby: seconds between check-ins with the primary.
    peer_interval: int = 60
    # Primary only: seconds between update checks; 0 = only on Check now.
    update_interval: int = 21600
    # Hours (hub local time, start inclusive, end exclusive) when images are
    # rescanned; images never scanned are scanned at any time. None: any time.
    scan_window: tuple[int, int] | None = (1, 6)
    # Hand the worker nightly port scans of the nodes' LAN addresses.
    port_scan: bool = True
    # Check once a minute that each container's web address answers.
    service_checks: bool = True
    # Download CISA's list of exploited vulnerabilities (see exploited.py).
    exploited_list: bool = True
    # Daily copies of ops.db kept in data_dir/backups (0: none), made after
    # this hour (hub local time).
    backup_keep: int = 7
    backup_hour: int = 3
    # Dashboard TLS: "off", "self-signed" or "files" (owner's certificate).
    web_tls: str = "off"
    web_tls_cert_file: Path | None = None
    web_tls_key_file: Path | None = None
    # Extra names for the self-signed dashboard certificate.
    web_tls_names: tuple[str, ...] = ()
    # Tailscale device checks with a read-only OAuth client (optional).
    tailscale_client_id: str | None = None
    tailscale_secret_file: Path | None = None
    tailscale_tailnet: str = "-"
    # Reverse proxies believed about the client's address, scheme and host.
    trusted_proxies: tuple[Any, ...] = ()
    # The session cookie's Secure flag: "auto" (when the dashboard is
    # reached over HTTPS), "on" or "off".
    cookie_secure: str = "auto"
    # Extra origins allowed to make changes (e.g. https://ops.example.internal).
    allowed_origins: tuple[str, ...] = ()
    # Registry hosts on a private network the update checker may contact.
    private_registries: tuple[str, ...] = ()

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
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        role = env.get("OPS_HUB_ROLE", "primary").strip().lower()
        if role not in ROLES:
            raise ConfigError(f"OPS_HUB_ROLE must be one of {ROLES}, got {role!r}")

        def path(name: str) -> Path | None:
            value = env.get(name, "").strip()
            return Path(value) if value else None

        primary_url = env.get("OPS_PRIMARY_URL", "").strip().rstrip("/") or None
        primary_fp = env.get("OPS_PRIMARY_FINGERPRINT", "").strip().lower() or None
        peer_key_file = path("OPS_PEER_KEY_FILE")
        interval = env.get("OPS_PEER_INTERVAL", "60").strip()
        if not interval.isdigit() or not 15 <= int(interval) <= 3600:
            raise ConfigError(f"OPS_PEER_INTERVAL must be whole seconds between 15 and 3600, got {interval!r}")
        if role == "standby":
            missing = [
                n
                for n, v in (
                    ("OPS_PRIMARY_URL", primary_url),
                    ("OPS_PRIMARY_FINGERPRINT", primary_fp),
                    ("OPS_PEER_KEY_FILE", peer_key_file),
                )
                if not v
            ]
            if missing:
                raise ConfigError(f"a standby hub needs {', '.join(missing)}")
            if not primary_url.startswith("https://"):
                raise ConfigError(f"OPS_PRIMARY_URL must be the primary's agent endpoint, https://HOST:8443; got {primary_url!r}")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", primary_fp):
                raise ConfigError("OPS_PRIMARY_FINGERPRINT must look like sha256: followed by 64 hex digits")

        web_tls = env.get("OPS_WEB_TLS", "off").strip().lower() or "off"
        if web_tls not in ("off", "self-signed", "files"):
            raise ConfigError(f"OPS_WEB_TLS must be off, self-signed or files; got {web_tls!r}")
        web_cert, web_key = path("OPS_WEB_TLS_CERT_FILE"), path("OPS_WEB_TLS_KEY_FILE")
        if web_tls == "files":
            if not web_cert or not web_key:
                raise ConfigError("OPS_WEB_TLS=files needs OPS_WEB_TLS_CERT_FILE and OPS_WEB_TLS_KEY_FILE")
            for name, f in (("OPS_WEB_TLS_CERT_FILE", web_cert), ("OPS_WEB_TLS_KEY_FILE", web_key)):
                if not f.is_file():
                    raise ConfigError(f"{name}: {f} doesn't exist or isn't a file")
        elif web_cert or web_key:
            raise ConfigError("OPS_WEB_TLS_CERT_FILE and OPS_WEB_TLS_KEY_FILE are only used with OPS_WEB_TLS=files")
        web_names = tuple(n.strip() for n in env.get("OPS_WEB_TLS_NAMES", "").split(",") if n.strip())
        for n in web_names:
            if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", n):
                raise ConfigError(f"OPS_WEB_TLS_NAMES: {n!r} isn't a host name or address")

        try:
            proxies = guard.parse_networks(env.get("OPS_TRUSTED_PROXIES", ""))
        except ValueError as exc:
            raise ConfigError(f"OPS_TRUSTED_PROXIES: {exc}") from None
        cookie_secure = env.get("OPS_COOKIE_SECURE", "auto").strip().lower() or "auto"
        if cookie_secure not in ("auto", "on", "off"):
            raise ConfigError(f"OPS_COOKIE_SECURE must be auto, on or off; got {cookie_secure!r}")
        origins = tuple(o.strip().rstrip("/") for o in env.get("OPS_ALLOWED_ORIGINS", "").split(",") if o.strip())
        for o in origins:
            if not re.fullmatch(r"https?://[A-Za-z0-9.\[\]:-]{1,260}", o):
                raise ConfigError(f"OPS_ALLOWED_ORIGINS: {o!r} isn't an origin like https://ops.example.internal")

        private_registries = tuple(h.strip().lower() for h in env.get("OPS_PRIVATE_REGISTRIES", "").split(",") if h.strip())
        for h in private_registries:
            if not re.fullmatch(r"[a-z0-9.\[\]:-]{1,253}", h):
                raise ConfigError(f"OPS_PRIVATE_REGISTRIES: {h!r} isn't a host name")

        return cls(
            private_registries=tuple(h.split(":")[0] if h.count(":") == 1 else h for h in private_registries),
            trusted_proxies=proxies,
            cookie_secure=cookie_secure,
            allowed_origins=origins,
            role=role,
            hub_name=env.get("OPS_HUB_NAME", "hub").strip() or "hub",
            web_listen=_listen(env.get("OPS_HUB_LISTEN", "0.0.0.0:8080"), "OPS_HUB_LISTEN"),
            agent_listen=_listen(env.get("OPS_AGENT_LISTEN", "0.0.0.0:8443"), "OPS_AGENT_LISTEN"),
            data_dir=path("OPS_DATA_DIR") or Path("/data"),
            web_dir=path("OPS_WEB_DIR"),
            themes_dir=path("OPS_THEMES_DIR"),
            app_icons_dir=path("OPS_APP_ICONS_DIR"),
            icon_cdn=_icon_cdn(env.get("OPS_ICON_CDN", "https://cdn.jsdelivr.net")),
            admin_password_file=path("OPS_ADMIN_PASSWORD_FILE"),
            offline_after=float(env.get("OPS_OFFLINE_AFTER", "60")),
            agent_interval=int(env.get("OPS_AGENT_INTERVAL", "10")),
            live_interval=_live_interval(env.get("OPS_LIVE_INTERVAL", "2")),
            ntfy_url=_ntfy_url(env.get("OPS_NTFY_URL", "")),
            ntfy_topic=env.get("OPS_NTFY_TOPIC", "").strip() or None,
            ntfy_token_file=path("OPS_NTFY_TOKEN_FILE"),
            secret_key_file=path("OPS_SECRET_KEY_FILE"),
            primary_url=primary_url,
            primary_fingerprint=primary_fp,
            peer_key_file=peer_key_file,
            peer_interval=int(interval),
            update_interval=_update_interval(env.get("OPS_UPDATE_INTERVAL", "21600")),
            scan_window=_scan_window(env.get("OPS_SCAN_WINDOW", "01-06")),
            port_scan=_on_off(env.get("OPS_PORT_SCAN", "on"), "OPS_PORT_SCAN"),
            service_checks=_on_off(env.get("OPS_SERVICE_CHECKS", "on"), "OPS_SERVICE_CHECKS"),
            exploited_list=_on_off(env.get("OPS_EXPLOITED_LIST", "on"), "OPS_EXPLOITED_LIST"),
            backup_keep=_whole(env.get("OPS_BACKUP_KEEP", "7"), "OPS_BACKUP_KEEP", 0, 60),
            backup_hour=_whole(env.get("OPS_BACKUP_HOUR", "3"), "OPS_BACKUP_HOUR", 0, 23),
            tailscale_client_id=env.get("OPS_TAILSCALE_CLIENT_ID", "").strip() or None,
            tailscale_secret_file=path("OPS_TAILSCALE_CLIENT_SECRET_FILE"),
            tailscale_tailnet=_tailnet(env.get("OPS_TAILSCALE_TAILNET", "-")),
            web_tls=web_tls,
            web_tls_cert_file=web_cert,
            web_tls_key_file=web_key,
            web_tls_names=web_names,
        )


def _tailnet(value: str) -> str:
    v = value.strip() or "-"
    if not re.fullmatch(r"[A-Za-z0-9._@-]{1,100}", v):
        raise ConfigError(f"OPS_TAILSCALE_TAILNET must be a tailnet name or -, got {value!r}")
    return v


def _whole(value: str, name: str, low: int, high: int) -> int:
    try:
        n = int(value.strip())
    except ValueError:
        n = low - 1
    if not low <= n <= high:
        raise ConfigError(f"{name} must be a whole number from {low} to {high}, got {value!r}")
    return n


def _on_off(value: str, name: str) -> bool:
    v = value.strip().lower()
    if v in ("on", "true", "yes", "1", ""):
        return True
    if v in ("off", "false", "no", "0"):
        return False
    raise ConfigError(f"{name} must be on or off, got {value!r}")


def _scan_window(value: str) -> tuple[int, int] | None:
    value = value.strip().lower()
    if value in ("any", "always", ""):
        return None
    m = re.fullmatch(r"([0-9]{1,2})-([0-9]{1,2})", value)
    if not m or not 0 <= int(m[1]) <= 23 or not 0 <= int(m[2]) <= 24 or int(m[1]) == int(m[2]) % 24:
        raise ConfigError(f"OPS_SCAN_WINDOW must look like 01-06 (hours, hub local time) or any; got {value!r}")
    return int(m[1]), int(m[2])


def _update_interval(value: str) -> int:
    value = value.strip().lower()
    if value in ("0", "off"):
        return 0
    try:
        seconds = int(value)
    except ValueError:
        seconds = -1
    if not 3600 <= seconds <= 7 * 86400:
        raise ConfigError(f"OPS_UPDATE_INTERVAL must be 0 (off) or seconds between 3600 and 604800, got {value!r}")
    return seconds


def _ntfy_url(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"OPS_NTFY_URL must start with http:// or https://, got {value!r}")
    return value.rstrip("/")


def _live_interval(value: str) -> float:
    """OPS_LIVE_INTERVAL: 0 (off) or 1 to 10 seconds."""
    v = float(value.strip() or "2")
    if v == 0:
        return 0.0
    if not 1 <= v <= 10:
        raise ValueError("OPS_LIVE_INTERVAL must be 0 (off) or 1 to 10 seconds")
    return v


def _icon_cdn(value: str) -> str | None:
    """`off` (or empty) switches icons off. Otherwise an https origin that
    serves the same paths as jsDelivr, such as a self-hosted mirror."""
    value = value.strip().rstrip("/")
    if value.lower() in ("", "off", "none", "false"):
        return None
    m = re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?", value)
    if not m:
        raise ConfigError(f"OPS_ICON_CDN must be an https:// origin without a path, or off; got {value!r}")
    return value
