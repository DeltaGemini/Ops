# SPDX-License-Identifier: AGPL-3.0-or-later
"""Themes: the built-in ones plus custom token files from the themes folder.

A custom theme is a JSON file such as `my-theme.json`:

    {"label": "My theme",
     "swatches": ["#101010", "#ff9900", "#9999ff"],
     "tokens": {"color-bg": "#101010", "color-accent": "#ff9900"}}

Token names are the design-token CSS variables without the `--ops-` prefix.
`base` is the built-in theme it builds on: light, dark (the default),
jefferies, occupation, collective, island, vaporwave or sortie. See docs/themes.md for the tokens a theme can set.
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
    # Original sci-fi theme: colour-blocked frames with rounded elbows (see
    # web/src/styles/tokens.css). Called "console" before 0.12.
    {"id": "jefferies", "label": "Jefferies", "builtin": True, "swatches": ["#000000", "#ff9c3d", "#c99cf0", "#8fa8ff"]},
    # Original colour-blocked theme: aqua and dusty-rose blocks with black
    # seams, segmented meters, chevron section bars. Called "jefferies" in
    # 0.11.1.
    {"id": "occupation", "label": "Occupation", "builtin": True,
     "swatches": ["#000000", "#3ef2df", "#b8606f", "#f2e23c"]},
    # Original theme of glowing nodes: neon-green rings and glows, thin gold
    # crosshair lines, capsule shapes, beaded meters.
    {"id": "collective", "label": "Collective", "builtin": True,
     "swatches": ["#010402", "#8cff3c", "#e8c33a", "#3fdc6a"]},
    # Original light theme in a 1960s seaside-modern mood: sand and cream,
    # lagoon teal, coral and palm green, striped header and tile bands.
    {"id": "island", "label": "Island Base", "builtin": True,
     "swatches": ["#f3ead6", "#127f86", "#e35d3d", "#2f8a49", "#f0b429"]},
    # Original 1980s-revival theme: a night-to-sunset sky with a striped sun
    # sinking into a cyan grid, see-through tiles, neon pink, purple and cyan.
    {"id": "vaporwave", "label": "Vaporwave", "builtin": True,
     "swatches": ["#2b0b52", "#ff71ce", "#01cdfe", "#b967ff", "#05ffa1"]},
    # Original command-room theme: amber line work on warm black over a faint
    # honeycomb, hazard stripes, violet and mint; red only for trouble.
    {"id": "sortie", "label": "Sortie", "builtin": True,
     "swatches": ["#060405", "#f08724", "#a98bff", "#5ee39b", "#e31c18"]},
]
# Old built-in ids a custom theme may still name as its base.
_OLD_BASES = {"console": "jefferies"}
# Ids no custom theme may take (old built-in names included, so a stored
# choice never silently points at someone's file).
_RESERVED = {t["id"] for t in BUILTIN} | {"console"}
DEFAULT_THEME = "dark"

_ID = re.compile(r"^[a-z0-9-]{1,64}$")
_TOKEN = re.compile(r"^[a-z0-9-]{1,64}$")
# Values may not break out of a CSS declaration.
_BAD_VALUE = re.compile(r"[;{}<>\\]|url\s*\(|expression\s*\(|@import", re.IGNORECASE)


def _custom(path: Path) -> dict[str, Any] | None:
    theme_id = path.stem.lower()
    if not _ID.match(theme_id) or theme_id in _RESERVED:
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
        "base": _base(data.get("base")),
        "swatches": swatches,
        "tokens": tokens,
    }


def _base(value: Any) -> str:
    value = _OLD_BASES.get(value, value)
    return value if value in {t["id"] for t in BUILTIN} else "dark"


def list_themes(themes_dir: Path | None) -> list[dict[str, Any]]:
    themes = [dict(t) for t in BUILTIN]
    if themes_dir and themes_dir.is_dir():
        for path in sorted(themes_dir.glob("*.json"))[:50]:
            theme = _custom(path)
            if theme:
                themes.append(theme)
    return themes
