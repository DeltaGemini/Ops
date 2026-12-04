# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit, part 5: Tailscale devices and key expiry.

Optional. With a Tailscale OAuth client that may only read devices, the hub
in control lists the tailnet's devices every 4 hours and warns before a
device's node key expires (a device whose key expires drops off the
tailnet until someone logs it in again), when a device's client has an
update, and when a device waits for approval.

Only two requests are made, both to api.tailscale.com: the OAuth token
(client credentials) and the device list. The client secret is read from a
file (OPS_TAILSCALE_CLIENT_SECRET_FILE) and never logged or stored. The
device list is kept as a setting, so a standby has it after a takeover.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from . import __version__

log = logging.getLogger("ops.tailscale")

API = "https://api.tailscale.com"
SETTING = "tailscale"
EVERY = 4 * 3600
RETRY = 3600
TIMEOUT = 20
MAX_BODY = 4 * 1024 * 1024
WARN_DAYS = 14
URGENT_DAYS = 3
OFFLINE_DAYS = 30
FIX = "https://tailscale.com/kb/1028/key-expiry"


class TailscaleError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return None


def _request(url: str, method: str = "GET", data: bytes | None = None,
             headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, data=data,
                                 headers={"User-Agent": f"ops-hub/{__version__}", **(headers or {})})
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            body = resp.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise TailscaleError("Tailscale's answer is too large")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise TailscaleError(f"can't reach api.tailscale.com: {getattr(exc, 'reason', exc)}") from None


def _time(value: Any) -> float | None:
    """RFC 3339 → seconds; None for missing or the zero time Tailscale
    sends when a key never expires."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def fetch(client_id: str, secret: str, tailnet: str = "-", request: Any = _request) -> list[dict[str, Any]]:
    """The tailnet's devices, as Ops keeps them."""
    form = urllib.parse.urlencode({"client_id": client_id, "client_secret": secret,
                                   "grant_type": "client_credentials"}).encode()
    status, body = request(f"{API}/api/v2/oauth/token", "POST", form,
                           {"Content-Type": "application/x-www-form-urlencoded"})
    if status in (400, 401, 403):
        raise TailscaleError("Tailscale refused the OAuth client: check the client ID and secret")
    if status != 200:
        raise TailscaleError(f"Tailscale's token endpoint answered {status}")
    try:
        token = json.loads(body)["access_token"]
    except (ValueError, KeyError, TypeError):
        raise TailscaleError("Tailscale sent an unexpected token answer") from None
    status, body = request(f"{API}/api/v2/tailnet/{urllib.parse.quote(tailnet, safe='-.@')}/devices?fields=all", "GET",
                           None, {"Authorization": f"Bearer {token}"})
    if status == 403:
        raise TailscaleError("the OAuth client may not read devices: give it the devices read scope")
    if status != 200:
        raise TailscaleError(f"Tailscale's device list answered {status}")
    try:
        raw = json.loads(body).get("devices")
    except (ValueError, AttributeError):
        raw = None
    if not isinstance(raw, list):
        raise TailscaleError("Tailscale sent an unexpected device list")
    out = []
    for d in raw[:500]:
        if not isinstance(d, dict):
            continue
        out.append({
            "name": str(d.get("name") or "")[:200],
            "hostname": str(d.get("hostname") or "")[:100],
            "os": str(d.get("os") or "")[:40],
            "client_version": str(d.get("clientVersion") or "")[:60],
            "update_available": bool(d.get("updateAvailable")),
            "last_seen": _time(d.get("lastSeen")),
            "expires": _time(d.get("expires")),
            "key_expiry_disabled": bool(d.get("keyExpiryDisabled")),
            "authorized": d.get("authorized") is not False,
            "external": bool(d.get("isExternal")),
            "tags": [str(t)[:60] for t in (d.get("tags") or [])[:10]],
        })
    out.sort(key=lambda d: d["name"])
    return out


def result(db: Any) -> dict[str, Any]:
    raw = db.get_setting(SETTING) or {}
    return raw if isinstance(raw, dict) else {}


class TailscaleCheck:
    """Lists the devices every 4 hours, from the hub in control only."""

    def __init__(self, state: Any):
        self.state = state
        self.attempted = 0.0
        self.task: asyncio.Task | None = None
        self.request = _request

    @property
    def configured(self) -> bool:
        s = self.state.settings
        return bool(s.tailscale_client_id and s.tailscale_secret_file)

    def due(self, now: float) -> bool:
        if not self.configured or not self.state.writable or (self.task and not self.task.done()):
            return False
        last = float(result(self.state.db).get("checked_at") or 0)
        return now - last >= EVERY and now - self.attempted >= RETRY

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if self.due(now):
            self.attempted = now
            self.task = asyncio.get_running_loop().create_task(asyncio.to_thread(self.check, now))

    def check(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        s = self.state.settings
        entry: dict[str, Any] = {"checked_at": now, "ok": False, "error": None,
                                 "devices": result(self.state.db).get("devices") or []}
        try:
            secret = s.tailscale_secret_file.read_text().strip()
            if not secret:
                raise TailscaleError("the client secret file is empty")
            entry["devices"] = fetch(s.tailscale_client_id, secret, s.tailscale_tailnet, self.request)
            entry["ok"] = True
        except OSError as exc:
            entry["error"] = f"can't read the client secret file: {exc.strerror or exc}"
        except TailscaleError as exc:
            entry["error"] = str(exc)
        if entry["error"]:
            log.warning("Tailscale check failed: %s", entry["error"])
        self.state.db.set_setting(SETTING, entry)
        return entry


def status(state: Any) -> dict[str, Any] | None:
    check = getattr(state, "tailscale", None)
    if check is None or not check.configured:
        return None
    r = result(state.db)
    return {"checked_at": r.get("checked_at"), "ok": r.get("ok"), "error": r.get("error"),
            "devices": len(r.get("devices") or [])}


# --- findings -----------------------------------------------------------------


def _finding(rule: str, severity: str, device: str, title: str, detail: str, fix: str | None = None) -> dict[str, Any]:
    return {"id": f"{rule}:tailscale/{device}", "rule": rule, "severity": severity, "title": title,
            "detail": detail, "fix": fix, "node": f"Tailscale: {device}", "container": "",
            "key": f"tailscale:{device}"}


def findings(db: Any, now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    r = result(db)
    out: list[dict[str, Any]] = []
    when = time.strftime("%d %b %Y %H:%M", time.localtime(r.get("checked_at") or 0))
    seen = f"From the Tailscale API on {when}."
    for d in r.get("devices") or []:
        if d.get("external"):
            continue  # shared into the tailnet by someone else: not yours to fix
        name = (d.get("name") or d.get("hostname") or "?").split(".")[0]
        expires = d.get("expires")
        if expires and not d.get("key_expiry_disabled"):
            days = (expires - now) / 86400
            date = time.strftime("%d %b %Y", time.localtime(expires))
            if days < 0:
                out.append(_finding("tailscale_key_expired", "critical", name, "Tailscale key expired",
                                    f"Its key expired on {date}, so it's off the tailnet until you log it in again "
                                    f"(tailscale up). For servers, consider disabling key expiry. {seen}", FIX))
            elif days <= WARN_DAYS:
                out.append(_finding("tailscale_key_expiry", "high" if days <= URGENT_DAYS else "medium", name,
                                    f"Tailscale key expires in {max(0, int(days))} day{'s' if int(days) != 1 else ''}",
                                    f"On {date} it drops off the tailnet until someone logs it in again. Re-authenticate "
                                    f"it before then, or disable key expiry for this device in the admin console. {seen}",
                                    FIX))
        if not d.get("authorized", True):
            out.append(_finding("tailscale_unauthorized", "medium", name, "Tailscale device waiting for approval",
                                f"It joined the tailnet but isn't approved: approve it if you know it, remove it if "
                                f"you don't. {seen}"))
        if d.get("update_available"):
            out.append(_finding("tailscale_update", "low", name, "Tailscale client update available",
                                f"It runs Tailscale {d.get('client_version') or '(unknown version)'}; a newer client "
                                f"is out. {seen}", "https://tailscale.com/kb/1067/update"))
        last = d.get("last_seen")
        if last and now - last > OFFLINE_DAYS * 86400:
            out.append(_finding("tailscale_stale_device", "low", name, "Tailscale device unused for a month",
                                f"Last seen {time.strftime('%d %b %Y', time.localtime(last))}. Remove it from the "
                                f"tailnet if it's gone: an old device keeps its access. {seen}"))
    return out
