# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin login: password check, signed session cookies and login throttling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

SESSION_COOKIE = "ops_session"
# A session lasts 90 days and renews itself (at most once a day) while it is
# used, so someone who opens the dashboard regularly stays signed in.
SESSION_LIFETIME = 90 * 24 * 3600
SESSION_RENEW_AFTER = 24 * 3600
# After a renewal the old token keeps working this long, for requests the
# browser already sent with it.
RENEWAL_GRACE = 60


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
    """Signed session tokens that can still be ended.

    A token is signed with the hub's session key and carries a random ID,
    the session generation and a mark of the admin password. It stops
    working when:

    - it expires (90 days, renewed while used);
    - you sign out (its ID is remembered as ended until it would expire);
    - you sign out everywhere (the generation goes up);
    - the admin password file changes (the mark no longer matches).

    Ended IDs and the generation are kept in a small file next to the key,
    per hub: a standby doesn't copy them.
    """

    MAX_ENDED = 5000

    def __init__(self, secret: bytes, lifetime: int = SESSION_LIFETIME, store: Path | None = None,
                 password: Callable[[], str | None] | None = None):
        self._secret = secret
        self.lifetime = lifetime
        self._store = store
        self._password = password
        self._lock = threading.Lock()
        self._generation = 0
        # session ID → (when it stops working, when it would have expired)
        self._ended: dict[str, tuple[float, int]] = {}
        self._load()

    # --- the store ------------------------------------------------------

    def _load(self) -> None:
        if self._store is None or not self._store.is_file():
            return
        try:
            data = json.loads(self._store.read_text(encoding="utf-8"))
            self._generation = int(data.get("generation") or 0)
            self._ended = {str(k): (float(v[0]), int(v[1])) for k, v in (data.get("ended") or {}).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            # A damaged file: start a new generation, which ends every session.
            self._generation, self._ended = int(time.time()), {}

    def _save(self) -> None:
        if self._store is None:
            return
        tmp = self._store.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"generation": self._generation, "ended": {k: list(v) for k, v in self._ended.items()}}, fh)
        os.replace(tmp, self._store)

    def _mark(self) -> str:
        """A short keyed mark of the current admin password."""
        password = self._password() if self._password else None
        if not password:
            return ""
        return _b64(hmac.new(self._secret, b"password:" + password.encode("utf-8"), hashlib.sha256).digest()[:12])

    # --- tokens ---------------------------------------------------------

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._secret, payload.encode("ascii"), hashlib.sha256).digest())

    def issue(self, now: float | None = None, remember: bool = True) -> str:
        """A signed session token. `remember` False means the browser keeps
        the cookie only until it closes (the token itself still expires)."""
        now = time.time() if now is None else now
        body = {"sub": "admin", "exp": int(now + self.lifetime), "n": secrets.token_hex(12), "r": 1 if remember else 0,
                "g": self._generation, "p": self._mark()}
        payload = _b64(json.dumps(body, separators=(",", ":")).encode("utf-8"))
        return f"{payload}.{self._sign(payload)}"

    def _body(self, token: str | None, now: float | None = None) -> dict | None:
        if not token or token.count(".") != 1 or len(token) > 1024:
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
        if body.get("g", 0) != self._generation:
            return None
        ended = self._ended.get(str(body.get("n")))
        if ended is not None and ended[0] <= now:
            return None
        if not hmac.compare_digest(str(body.get("p", "")), self._mark()):
            return None
        return body

    def valid(self, token: str | None, now: float | None = None) -> bool:
        return self._body(token, now) is not None

    def renewal(self, token: str | None, now: float | None = None) -> tuple[str, bool] | None:
        """A fresh token for a valid one issued more than a day ago, with
        whether it is remembered; None when no renewal is due. The old
        token stops working a minute later (requests already on their way
        still get through), so a copy of it stops working too."""
        now = time.time() if now is None else now
        body = self._body(token, now)
        if body is None or body["exp"] - now > self.lifetime - SESSION_RENEW_AFTER:
            return None
        remember = body.get("r", 1) != 0
        self._end(body, now, grace=RENEWAL_GRACE)
        return self.issue(now, remember), remember

    def _end(self, body: dict, now: float, grace: float = 0) -> None:
        with self._lock:
            self._ended = {n: v for n, v in self._ended.items() if v[1] > now}
            self._ended[str(body.get("n"))] = (now + grace, int(body["exp"]))
            if len(self._ended) > self.MAX_ENDED:
                # Too many to remember: end every session instead.
                self._generation += 1
                self._ended = {}
            self._save()

    def end(self, token: str | None, now: float | None = None) -> bool:
        """Sign one session out for good. False when it wasn't valid."""
        now = time.time() if now is None else now
        body = self._body(token, now)
        if body is None:
            return False
        self._end(body, now)
        return True

    def end_all(self) -> None:
        """Sign out everywhere: every token issued so far stops working."""
        with self._lock:
            self._generation += 1
            self._ended = {}
            self._save()


class AdminPassword:
    """The single local admin password, read from a mounted secret file."""

    def __init__(self, path: Path | None):
        self.path = path

    @property
    def configured(self) -> bool:
        return self.path is not None and self.path.is_file()

    def current(self) -> str | None:
        """The password as the file holds it now; read again only when the
        file changes."""
        if not self.configured:
            return None
        try:
            st = self.path.stat()  # type: ignore[union-attr]
        except OSError:
            return None
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        if getattr(self, "_cache_key", None) != key:
            self._cache = self.path.read_text(encoding="utf-8").strip()  # type: ignore[union-attr]
            self._cache_key = key
        return self._cache or None

    def check(self, attempt: str) -> bool:
        expected = self.current()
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
