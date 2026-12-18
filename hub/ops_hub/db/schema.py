# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tables, change counters and migrations for the hub database."""

from __future__ import annotations

import hashlib

SCHEMA_VERSION = 3

# Theme ids were renamed in 0.12: "console" became "jefferies", and the
# theme 0.11.1 called "jefferies" became "occupation". Databases and setups
# from before carry no "theme_names" marker and are moved over once.
THEME_NAMES = "2"
OLD_THEME_IDS = {"console": "jefferies", "jefferies": "occupation"}

def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nodes (
    name        TEXT PRIMARY KEY,
    key_hash    TEXT NOT NULL UNIQUE,
    address     TEXT,
    created_at  REAL NOT NULL,
    last_seen   REAL,
    agent_info  TEXT,
    snapshot    TEXT,
    snapshot_at REAL
);
-- Metrics history: full resolution for 48 hours ...
CREATE TABLE IF NOT EXISTS samples (
    node   TEXT NOT NULL,
    series TEXT NOT NULL,
    ts     INTEGER NOT NULL,
    value  REAL NOT NULL,
    PRIMARY KEY (node, series, ts)
) WITHOUT ROWID;
-- ... and 5-minute averages for 30 days.
CREATE TABLE IF NOT EXISTS rollups (
    node   TEXT NOT NULL,
    series TEXT NOT NULL,
    ts     INTEGER NOT NULL,
    avg    REAL NOT NULL,
    min    REAL NOT NULL,
    max    REAL NOT NULL,
    n      INTEGER NOT NULL,
    PRIMARY KEY (node, series, ts)
) WITHOUT ROWID;
-- Outages as seen by the hub (source 'hub') and reported afterwards by the
-- node's agent (source 'agent').
CREATE TABLE IF NOT EXISTS outages (
    id            INTEGER PRIMARY KEY,
    node          TEXT NOT NULL,
    source        TEXT NOT NULL,
    started_at    REAL NOT NULL,
    ended_at      REAL,
    local_network TEXT
);
CREATE INDEX IF NOT EXISTS outages_node ON outages (node, started_at);
-- Other hubs allowed to copy this hub's database (the standby). Keys are
-- stored only as a hash.
CREATE TABLE IF NOT EXISTS peers (
    name       TEXT PRIMARY KEY,
    key_hash   TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen  REAL,
    info       TEXT
);
-- Update and rollback jobs: what was asked, each step's result.
CREATE TABLE IF NOT EXISTS update_jobs (
    id          TEXT PRIMARY KEY,
    created_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,
    data        TEXT NOT NULL
);
-- Per-tile widget settings. `secret` is encrypted (see secretbox.py).
CREATE TABLE IF NOT EXISTS widget_config (
    item         TEXT PRIMARY KEY,
    url          TEXT,
    secret       TEXT,
    insecure_tls INTEGER NOT NULL DEFAULT 0,
    updated_at   REAL NOT NULL
);
"""

# Change counters kept for this connection only (TEMP: nothing is stored).
# "setup" goes up whenever anything export_setup() returns may have
# changed, "settings" whenever any setting does. Triggers keep them, so no
# write path can forget to.
_REVISIONS = """
CREATE TEMP TABLE IF NOT EXISTS revisions (name TEXT PRIMARY KEY, n INTEGER NOT NULL);
INSERT OR IGNORE INTO revisions VALUES ('setup', 0), ('settings', 0);
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_ins AFTER INSERT ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_upd AFTER UPDATE ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_settings_del AFTER DELETE ON main.settings
  BEGIN UPDATE revisions SET n = n + 1 WHERE name IN ('setup', 'settings'); END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_ins AFTER INSERT ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_del AFTER DELETE ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_nodes_upd AFTER UPDATE OF name, key_hash, address, created_at, prefs ON main.nodes
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_ins AFTER INSERT ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_upd AFTER UPDATE ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
CREATE TEMP TRIGGER IF NOT EXISTS rev_widgets_del AFTER DELETE ON main.widget_config
  BEGIN UPDATE revisions SET n = n + 1 WHERE name = 'setup'; END;
"""

# Columns added after the first release, applied to older databases.
_NODE_COLUMNS = {
    "metrics": "TEXT",
    "metrics_at": "REAL",
    "prefs": "TEXT",
}


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
