# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTPS for the dashboard.

OPS_WEB_TLS chooses: "off" (plain HTTP, the default), "self-signed" (a
certificate the hub makes itself; browsers warn once) or "files" (the
owner's own certificate and key, for example from `tailscale cert` or an
ACME client). The agent endpoint is unaffected: it always uses its own
pinned certificate.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from cryptography import x509

from .config import Settings
from .tlscert import WEB_CERT_NAME, WEB_KEY_NAME, ensure_web_certificate, not_after

WARN_DAYS = 14
URGENT_DAYS = 3


def _names(settings: Settings) -> list[str]:
    names = ["localhost", "127.0.0.1"]
    if re.fullmatch(r"[A-Za-z0-9-]{1,63}", settings.hub_name):
        names.append(settings.hub_name.lower())
    for n in settings.web_tls_names:
        if n.lower() not in names:
            names.append(n.lower())
    return names


def _sans(cert_path: Path) -> set[str]:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return set()
    return {str(v).lower() for v in ext.get_values_for_type(x509.DNSName)} | {
        str(v) for v in ext.get_values_for_type(x509.IPAddress)
    }


def certificate(settings: Settings) -> tuple[Path, Path] | None:
    """The certificate and key the dashboard serves, or None for plain HTTP.
    A self-signed certificate is remade when the configured names change."""
    if settings.web_tls == "files":
        return settings.web_tls_cert_file, settings.web_tls_key_file  # type: ignore[return-value]
    if settings.web_tls != "self-signed":
        return None
    names = _names(settings)
    cert = settings.data_dir / WEB_CERT_NAME
    if cert.exists() and _sans(cert) != set(names):
        cert.unlink()
        (settings.data_dir / WEB_KEY_NAME).unlink(missing_ok=True)
    return ensure_web_certificate(settings.data_dir, names)


def _finding(rule: str, severity: str, title: str, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"id": f"{rule}:hub/dashboard", "rule": rule, "severity": severity, "title": title, "detail": detail,
            "fix": fix, "node": "This hub", "container": "", "key": "hub:dashboard"}


DOCS = "https://github.com/DeltaGemini/Ops/blob/main/docs/deploy.md#https-for-the-dashboard"


def findings(settings: Settings, now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    if settings.web_tls == "off":
        return [_finding(
            "dashboard_plain_http", "low", "Dashboard uses plain HTTP",
            "Your password, session and device tokens cross the network unencrypted. That's acceptable on a "
            "network you trust or over a VPN such as Tailscale, which encrypts traffic itself. Set OPS_WEB_TLS "
            "to use HTTPS.", DOCS)]
    if settings.web_tls != "files" or settings.web_tls_cert_file is None:
        return []
    try:
        expires = not_after(settings.web_tls_cert_file)
    except (OSError, ValueError) as exc:
        return [_finding("dashboard_cert_unreadable", "high", "Dashboard certificate can't be read",
                         f"{settings.web_tls_cert_file}: {exc}", DOCS)]
    days = (expires - now) / 86400
    date = time.strftime("%d %b %Y", time.localtime(expires))
    if days < 0:
        return [_finding("dashboard_cert_expired", "critical", "Dashboard certificate expired",
                         f"It expired on {date}; browsers now refuse the dashboard. Renew it, then restart the hub "
                         "so it loads the new one.", DOCS)]
    if days <= WARN_DAYS:
        n = max(0, int(days))
        return [_finding("dashboard_cert_expiry", "high" if days <= URGENT_DAYS else "medium",
                         f"Dashboard certificate expires in {n} day{'s' if n != 1 else ''}",
                         f"It expires on {date}. Renew it, then restart the hub: the hub reads the certificate "
                         "when it starts, so a renewed file isn't used until then.", DOCS)]
    return []
