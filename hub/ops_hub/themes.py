# SPDX-License-Identifier: AGPL-3.0-or-later
"""Themes: the built-in ones plus custom token files from the themes folder.

A custom theme is a JSON file such as `my-theme.json`:

    {"label": "My theme",
     "swatches": ["#101010", "#ff9900", "#9999ff"],
     "tokens": {"color-bg": "#101010", "color-accent": "#ff9900"}}

Token names are the design-token CSS variables without the `--ops-` prefix.
`base` is the built-in theme it builds on: light, dark (the default),
console or jefferies. See docs/themes.md for the tokens a theme can set.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("ops.themes")

BUILTIN = [
    {"id": "light", "label": "Light", "builtin": True, "swatches": ["#f6f7f9", "#2f6fde", "#1d2330"]},
    {"id": "dark", "label": "Dark", "builtin": True, "swatches": ["#11151c", "#5b9bff", "#e6e9ef"]},
    # Original sci-fi console theme (see web/src/styles/tokens.css).
    {"id": "console", "label": "Console", "builtin": True, "swatches": ["#000000", "#ff9c3d", "#c99cf0", "#8fa8ff"]},
    # Original industrial theme: amber section bars and cut corners.
    {"id": "jefferies", "label": "Jefferies", "builtin": True, "swatches": ["#0c0905", "#e8a33d", "#c8642a", "#f0c75a"]},
]
DEFAULT_THEME = "dark"

_ID = re.compile(r"^[a-z0-9-]{1,64}$")
_TOKEN = re.compile(r"^[a-z0-9-]{1,64}$")
# Values may not break out of a CSS declaration.
_BAD_VALUE = re.compile(r"[;{}<>\\]|url\s*\(|expression\s*\(|@import", re.IGNORECASE)


def _custom(path: Path) -> dict[str, Any] | None:
    theme_id = path.stem.lower()
    if not _ID.match(theme_id) or theme_id in {t["id"] for t in BUILTIN}:
        log.warning("ignoring theme %s: bad or reserved name", path.name)
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("ignoring theme %s: %s", path.name, exc)
        return None
    tokens = {
        k: str(v)
        for k, v in (data.get("tokens") or {}).items()
        if _TOKEN.match(str(k)) and not _BAD_VALUE.search(str(v)) and len(str(v)) <= 200
    }
    swatches = [str(s) for s in (data.get("swatches") or [])[:5] if not _BAD_VALUE.search(str(s))]
    return {
        "id": theme_id,
        "label": str(data.get("label") or theme_id)[:64],
        "builtin": False,
        # A custom theme builds on a built-in one: its tokens override that
        # theme's (the console base brings its condensed font and shapes).
        "base": data.get("base") if data.get("base") in ("light", "dark", "console", "jefferies") else "dark",
        "swatches": swatches,
        "tokens": tokens,
    }


def list_themes(themes_dir: Path | None) -> list[dict[str, Any]]:
    themes = [dict(t) for t in BUILTIN]
    if themes_dir and themes_dir.is_dir():
        for path in sorted(themes_dir.glob("*.json"))[:50]:
            theme = _custom(path)
            if theme:
                themes.append(theme)
    return themes
