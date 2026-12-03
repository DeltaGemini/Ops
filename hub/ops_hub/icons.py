# SPDX-License-Identifier: AGPL-3.0-or-later
"""Icon names for tiles.

Icons are not bundled. As in other homelab dashboards, the browser loads
them from a public CDN (jsDelivr by default; `OPS_ICON_CDN` changes it or
switches icons off). The hub itself never fetches them; it only picks a
default name for each tile.

Names follow the convention most homelab dashboards use, so names copied
from an existing dashboard config work unchanged:

    sonarr        Dashboard Icons (an optional .svg/.png/.webp picks the format)
    mdi-router    Material Design Icons
    si-github     Simple Icons
    sh-immich     selfh.st icons (an optional .svg/.png/.webp picks the format)
"""

from __future__ import annotations

import re
from typing import Any

REF_PATTERN = r"^[a-z0-9][a-z0-9._+-]{0,127}$"
_REF = re.compile(REF_PATTERN)

# Words in a host's OS name → icon, checked against the icon sets' indexes.
_OS_ICONS = [
    ("openmediavault", "openmediavault"),
    ("raspbian", "raspberry-pi"),
    ("cachyos", "sh-cachyos"),
    ("ubuntu", "sh-ubuntu"),
    ("debian", "sh-debian"),
    ("fedora", "fedora"),
    ("arch", "arch-linux"),
    ("alpine", "alpine-linux"),
    ("nixos", "nixos"),
    ("proxmox", "proxmox"),
    ("truenas", "truenas"),
    ("unraid", "unraid"),
    ("macos", "apple"),
]


def valid_ref(ref: str | None) -> str | None:
    ref = (ref or "").strip().lower()
    return ref if _REF.match(ref) else None


def container_icon(container: dict[str, Any], service_icon: str | None, repo: str) -> str | None:
    """Default icon for a container: an `ops.icon` label, then the icon of
    the service it was recognised as, then its image name. The UI shows a
    letter when no icon by that name exists."""
    label = valid_ref((container.get("labels") or {}).get("ops.icon"))
    if label:
        return label
    if service_icon is not None:
        return service_icon or None
    last = repo.rsplit("/", 1)[-1]
    return valid_ref(re.sub(r"-(server|app|web|nox)$", "", last))


def node_icon(os_name: str | None) -> str | None:
    text = (os_name or "").lower()
    for word, icon in _OS_ICONS:
        if word in text:
            return icon
    return "linux" if "linux" in text else None
