# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin login: password check, signed session cookies and login throttling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

SESSION_COOKIE = "ops_session"
# A session lasts 90 days and renews itself (at most once a day) while it is
# used, so someone who opens the dashboard regularly stays signed in.
SESSION_LIFETIME = 90 * 24 * 3600
SESSION_RENEW_AFTER = 24 * 3600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load_or_create_secret(path: Path) -> bytes:
    """Read the session signing key, creating it (mode 0600) on first start."""
    if path.exists():
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    path.parent.mkdir(parents=True, exist_ok=True)
    data = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return data


class Sessions:
    def __init__(self, secret: bytes, lifetime: int = SESSION_LIFETIME):
        self._secret = secret
        self.lifetime = lifetime

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._secret, payload.encode("ascii"), hashlib.sha256).digest())

    def issue(self, now: float | None = None, remember: bool = True) -> str:
        """A signed session token. `remember` False means the browser keeps
        the cookie only until it closes (the token itself still expires)."""
        now = time.time() if now is None else now
        body = {"sub": "admin", "exp": int(now + self.lifetime), "n": secrets.token_hex(8), "r": 1 if remember else 0}
        payload = _b64(json.dumps(body, separators=(",", ":")).encode("utf-8"))
        return f"{payload}.{self._sign(payload)}"

    def _body(self, token: str | None, now: float | None = None) -> dict | None:
        if not token or token.count(".") != 1:
            return None
        payload, signature = token.split(".")
        if not hmac.compare_digest(signature, self._sign(payload)):
            return None
        try:
            body = json.loads(_unb64(payload))
        except (ValueError, json.JSONDecodeError):
            return None
        now = time.time() if now is None else now
        if not isinstance(body, dict) or body.get("sub") != "admin":
            return None
        if not isinstance(body.get("exp"), int) or body["exp"] <= now:
            return None
        return body

    def valid(self, token: str | None, now: float | None = None) -> bool:
        return self._body(token, now) is not None

    def renewal(self, token: str | None, now: float | None = None) -> tuple[str, bool] | None:
        """A fresh token for a valid one issued more than a day ago, with
        whether it is remembered; None when no renewal is due."""
        now = time.time() if now is None else now
        body = self._body(token, now)
        if body is None or body["exp"] - now > self.lifetime - SESSION_RENEW_AFTER:
            return None
        remember = body.get("r", 1) != 0
        return self.issue(now, remember), remember


class AdminPassword:
    """The single local admin password, read from a mounted secret file."""

    def __init__(self, path: Path | None):
        self.path = path

    @property
    def configured(self) -> bool:
        return self.path is not None and self.path.is_file()

    def check(self, attempt: str) -> bool:
        if not self.configured:
            return False
        expected = self.path.read_text(encoding="utf-8").strip()  # type: ignore[union-attr]
        if not expected:
            return False
        # Compare digests so the comparison time does not depend on length.
        return hmac.compare_digest(
            hashlib.sha256(attempt.encode("utf-8")).digest(),
            hashlib.sha256(expected.encode("utf-8")).digest(),
        )


class LoginThrottle:
    """Lock a client out for a while after repeated failed logins."""

    def __init__(self, max_failures: int = 5, lockout: float = 60.0):
        self.max_failures = max_failures
        self.lockout = lockout
        self._failures: dict[str, tuple[int, float]] = {}

    def locked(self, client: str, now: float | None = None) -> float:
        """Seconds left on a lockout, or 0."""
        now = time.time() if now is None else now
        count, until = self._failures.get(client, (0, 0.0))
        return max(0.0, until - now) if count >= self.max_failures else 0.0

    def failed(self, client: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        count, _ = self._failures.get(client, (0, 0.0))
        count += 1
        until = now + self.lockout if count >= self.max_failures else 0.0
        self._failures[client] = (count, until)
        if len(self._failures) > 10_000:  # bound memory
            self._failures.clear()

    def succeeded(self, client: str) -> None:
        self._failures.pop(client, None)
