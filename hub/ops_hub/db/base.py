# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared core of the database mixins."""

from __future__ import annotations

import sqlite3
import threading


class Store:
    """One connection and its lock, shared by every part of Database."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
