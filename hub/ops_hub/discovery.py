# SPDX-License-Identifier: AGPL-3.0-or-later
"""Auto-discovery: match container images to known services and work out
the address to open for each one.

The catalogue only names services; it bundles no logos. Icon names refer
to the public icon sets the browser loads (see icons.py).
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    category: str
    # Container ports that serve the web UI, best first. None: unknown, so
    # guess from the published ports. Empty: no web UI, so nothing to check.
    web_ports: tuple[int, ...] | None = None
    # Icon name when it differs from the id; "" for none.
    icon_name: str | None = None

    @property
    def icon(self) -> str:
        return self.id if self.icon_name is None else self.icon_name


# Matched against the last path segment of the image repository, so
# "lscr.io/linuxserver/sonarr", "linuxserver/sonarr" and "hotio/sonarr" all
# match "sonarr". Widget types for these arrive in later phases.
_CATALOGUE: dict[str, Service] = {
    s.id: s
    for s in [
        Service("jellyfin", "Jellyfin", "media", (8096,)),
        Service("plex", "Plex", "media", (32400,)),
        Service("emby", "Emby", "media", (8096,)),
        Service("immich", "Immich", "media", (2283,)),
        Service("navidrome", "Navidrome", "media", (4533,)),
        Service("audiobookshelf", "Audiobookshelf", "media", (80,)),
        Service("sonarr", "Sonarr", "arr", (8989,)),
        Service("radarr", "Radarr", "arr", (7878,)),
        Service("lidarr", "Lidarr", "arr", (8686,)),
        Service("readarr", "Readarr", "arr", (8787,)),
        Service("prowlarr", "Prowlarr", "arr", (9696,)),
        Service("bazarr", "Bazarr", "arr", (6767,)),
        Service("jellyseerr", "Jellyseerr", "arr", (5055,)),
        Service("overseerr", "Overseerr", "arr", (5055,)),
        Service("qbittorrent", "qBittorrent", "downloads", (8080,)),
        Service("transmission", "Transmission", "downloads", (9091,)),
        Service("sabnzbd", "SABnzbd", "downloads", (8080,)),
        Service("nzbget", "NZBGet", "downloads", (6789,)),
        Service("adguardhome", "AdGuard Home", "network", (80, 3000), "adguard-home"),
        Service("pihole", "Pi-hole", "network", (80,), "pi-hole"),
        Service("nginx-proxy-manager", "Nginx Proxy Manager", "network", (81,)),
        Service("traefik", "Traefik", "network"),
        Service("caddy", "Caddy", "network"),
        Service("tailscale", "Tailscale", "network", ()),
        Service("wireguard", "WireGuard", "network", ()),
        Service("glances", "Glances", "monitoring", (61208,)),
        Service("dozzle", "Dozzle", "monitoring", (8080,)),
        Service("uptime-kuma", "Uptime Kuma", "monitoring", (3001,)),
        Service("grafana", "Grafana", "monitoring", (3000,)),
        Service("prometheus", "Prometheus", "monitoring", (9090,)),
        Service("ntfy", "ntfy", "monitoring", (80,)),
        Service("portainer", "Portainer", "admin", (9443, 9000)),
        Service("olivetin", "OliveTin", "admin", (1337,)),
        Service("homepage", "Homepage", "admin", (3000,)),
        Service("watchtower", "Watchtower", "admin", ()),
        Service("whats-up-docker", "What's Up Docker", "admin"),
        Service("socket-proxy", "Docker socket proxy", "admin", (), "docker"),
        Service("nextcloud", "Nextcloud", "apps"),
        Service("vaultwarden", "Vaultwarden", "apps"),
        Service("paperless-ngx", "Paperless-ngx", "apps"),
        Service("syncthing", "Syncthing", "apps", (8384,)),
        Service("gitea", "Gitea", "apps"),
        Service("forgejo", "Forgejo", "apps"),
        Service("home-assistant", "Home Assistant", "home", (8123,)),
        Service("node-red", "Node-RED", "home", (1880,)),
        Service("mosquitto", "Mosquitto", "home", ()),
        Service("frigate", "Frigate", "home", (8971, 5000)),
        Service("zigbee2mqtt", "Zigbee2MQTT", "home", (8080,)),
        # Ops itself: one name per part, so the tiles can be told apart.
        Service("ops-hub", "Ops hub", "admin", (8080,), ""),
        Service("ops-agent", "Ops agent", "admin", (), ""),
        Service("ops-worker", "Ops worker", "admin", (), ""),
    ]
}

# Image names that differ from the service id.
_ALIASES: dict[str, str] = {
    "adguard-home": "adguardhome",
    "immich-server": "immich",
    "qbittorrent-nox": "qbittorrent",
    "transmission-openvpn": "transmission",
    "homeassistant": "home-assistant",
    "home-assistant": "home-assistant",
    "docker-socket-proxy": "socket-proxy",
    "uptime-kuma": "uptime-kuma",
    "paperless": "paperless-ngx",
    "pi-hole": "pihole",
    "eclipse-mosquitto": "mosquitto",
}

_HTTPS_PORTS = {443, 8443, 9443}


def image_repository(image: str) -> str:
    """'lscr.io/linuxserver/sonarr:4.0@sha256:…' → 'linuxserver/sonarr'."""
    ref = image.split("@", 1)[0]
    parts = ref.split("/")
    if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        parts = parts[1:]
    last = parts[-1].split(":", 1)[0]
    parts[-1] = last
    return "/".join(parts).lower()


def service_for(image: str, labels: dict[str, str] | None = None) -> Service | None:
    labels = labels or {}
    wanted = labels.get("ops.widget") or labels.get("ops.service")
    if wanted and wanted.lower() in _CATALOGUE:
        return _CATALOGUE[wanted.lower()]
    repo = image_repository(image)
    last = repo.rsplit("/", 1)[-1]
    key = _ALIASES.get(last, last)
    if key in _CATALOGUE:
        return _CATALOGUE[key]
    # "immich-app/immich-server" style names: try the namespace too.
    if "/" in repo:
        namespace = repo.split("/", 1)[0]
        namespace = re.sub(r"-app$", "", namespace)
        key = _ALIASES.get(namespace, namespace)
        if key in _CATALOGUE:
            return _CATALOGUE[key]
    return None


def _loopback(ip: str | None) -> bool:
    return bool(ip) and (ip.startswith("127.") or ip == "::1")


def _network_peer(container: dict[str, Any], peers: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The container whose network this one shares (`network_mode:
    container:<id>`, which is what compose's `service:<name>` becomes), as
    when an app runs behind a VPN container that publishes its ports."""
    mode = str((container.get("config") or {}).get("network_mode") or "")
    if not mode.startswith(("container:", "service:")):
        return None
    ref = mode.split(":", 1)[1]
    if not ref:
        return None
    for p in peers:
        pid = str(p.get("id") or "")
        if p is container:
            continue
        if (pid and (pid.startswith(ref) or ref.startswith(pid))) or p.get("name") == ref:
            return p
    return None


def label_url(container: dict[str, Any]) -> str | None:
    """A container's `ops.url` label, when it is a plain http(s) address."""
    raw = str(((container.get("labels") or {}).get("ops.url")) or "").strip()
    if not raw or len(raw) > 500:
        return None
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return raw


def container_url(
    container: dict[str, Any],
    node_address: str | None,
    service: Service | None = None,
    peers: list[dict[str, Any]] | None = None,
) -> str | None:
    """Address to open for a container: an `ops.url` label, otherwise the
    node address plus the published TCP port most likely to be its web UI.
    A container on another container's network uses that container's
    published ports; one on the host's network uses its service's usual
    web port, since host networking publishes nothing."""
    labels = container.get("labels") or {}
    label = label_url(container)
    if label:
        return label
    if not node_address:
        return None
    web = service.web_ports if service else None
    if web == ():
        return None
    host = f"[{node_address}]" if ":" in node_address and not node_address.startswith("[") else node_address
    mode = str((container.get("config") or {}).get("network_mode") or "")
    if mode == "host":
        if not web:
            return None
        scheme = "https" if web[0] in _HTTPS_PORTS else "http"
        return f"{scheme}://{host}:{web[0]}"
    peer = _network_peer(container, peers or [])
    if peer is not None:
        container = peer
    ports = [
        p
        for p in container.get("ports") or []
        # Ports published only on loopback can't be reached from the hub.
        if p.get("public") and p.get("type", "tcp") == "tcp" and not _loopback(p.get("ip"))
    ]
    if not ports:
        return None

    def rank(p: dict[str, Any]) -> tuple[int, int, int]:
        private = p.get("private")
        if web and private in web:
            return (0, web.index(private), p["public"])
        if private == 80:
            return (1, 0, p["public"])
        if private in _HTTPS_PORTS:
            return (2, 0, p["public"])
        return (3, 0, p["public"])

    port = min(ports, key=rank)
    scheme = "https" if port.get("private") in _HTTPS_PORTS else "http"
    return f"{scheme}://{host}:{port['public']}"
