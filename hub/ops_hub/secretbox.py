# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption for widget credentials stored in the database.

Fernet (AES-128-CBC with HMAC-SHA256) from the cryptography package. The
key lives in its own file: OPS_SECRET_KEY_FILE if set, otherwise
widget-secrets.key in the data folder, created on first use. Keep it out
of database backups you copy elsewhere, and give the standby hub the same
file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    def __init__(self, key_file: Path, create: bool = True):
        self.key_file = key_file
        if not key_file.exists():
            if not create:
                raise FileNotFoundError(f"secret key file {key_file} is missing")
            key_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        self._fernet = Fernet(key_file.read_bytes().strip())

    def seal(self, value: dict[str, Any]) -> str:
        return self._fernet.encrypt(json.dumps(value).encode()).decode("ascii")

    def open(self, token: str) -> dict[str, Any] | None:
        """Decrypt, or None if the key changed or the value was tampered with."""
        try:
            return json.loads(self._fernet.decrypt(token.encode("ascii")))
        except (InvalidToken, ValueError):
            return None
