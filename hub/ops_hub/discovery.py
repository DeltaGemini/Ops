# SPDX-License-Identifier: AGPL-3.0-or-later
"""Auto-discovery: match container images to known services and work out
the address to open for each one.

The catalogue only names services; it bundles no logos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    category: str


# Matched against the last path segment of the image repository, so
# "lscr.io/linuxserver/sonarr", "linuxserver/sonarr" and "hotio/sonarr" all
# match "sonarr". Widget types for these arrive in later phases.
_CATALOGUE: dict[str, Service] = {
    s.id: s
    for s in [
        Service("jellyfin", "Jellyfin", "media"),
        Service("plex", "Plex", "media"),
        Service("emby", "Emby", "media"),
        Service("immich", "Immich", "media"),
        Service("navidrome", "Navidrome", "media"),
        Service("audiobookshelf", "Audiobookshelf", "media"),
        Service("sonarr", "Sonarr", "arr"),
        Service("radarr", "Radarr", "arr"),
        Service("lidarr", "Lidarr", "arr"),
        Service("readarr", "Readarr", "arr"),
        Service("prowlarr", "Prowlarr", "arr"),
        Service("bazarr", "Bazarr", "arr"),
        Service("jellyseerr", "Jellyseerr", "arr"),
        Service("overseerr", "Overseerr", "arr"),
        Service("qbittorrent", "qBittorrent", "downloads"),
        Service("transmission", "Transmission", "downloads"),
        Service("sabnzbd", "SABnzbd", "downloads"),
        Service("nzbget", "NZBGet", "downloads"),
        Service("adguardhome", "AdGuard Home", "network"),
        Service("pihole", "Pi-hole", "network"),
        Service("nginx-proxy-manager", "Nginx Proxy Manager", "network"),
        Service("traefik", "Traefik", "network"),
        Service("caddy", "Caddy", "network"),
        Service("tailscale", "Tailscale", "network"),
        Service("wireguard", "WireGuard", "network"),
        Service("glances", "Glances", "monitoring"),
        Service("dozzle", "Dozzle", "monitoring"),
        Service("uptime-kuma", "Uptime Kuma", "monitoring"),
        Service("grafana", "Grafana", "monitoring"),
        Service("prometheus", "Prometheus", "monitoring"),
        Service("ntfy", "ntfy", "monitoring"),
        Service("portainer", "Portainer", "admin"),
        Service("olivetin", "OliveTin", "admin"),
        Service("homepage", "Homepage", "admin"),
        Service("watchtower", "Watchtower", "admin"),
        Service("whats-up-docker", "What's Up Docker", "admin"),
        Service("socket-proxy", "Docker socket proxy", "admin"),
        Service("nextcloud", "Nextcloud", "apps"),
        Service("vaultwarden", "Vaultwarden", "apps"),
        Service("paperless-ngx", "Paperless-ngx", "apps"),
        Service("syncthing", "Syncthing", "apps"),
        Service("gitea", "Gitea", "apps"),
        Service("forgejo", "Forgejo", "apps"),
        Service("home-assistant", "Home Assistant", "home"),
        Service("node-red", "Node-RED", "home"),
        Service("mosquitto", "Mosquitto", "home"),
        Service("frigate", "Frigate", "home"),
        Service("zigbee2mqtt", "Zigbee2MQTT", "home"),
        Service("ops", "Ops", "admin"),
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
    "ops-hub": "ops",
    "ops-agent": "ops",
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


def container_url(container: dict[str, Any], node_address: str | None) -> str | None:
    """Address to open for a container: an `ops.url` label, otherwise the
    node address plus the first published TCP port."""
    labels = container.get("labels") or {}
    if labels.get("ops.url"):
        return labels["ops.url"]
    if not node_address:
        return None
    ports = sorted(
        (p for p in container.get("ports") or [] if p.get("public") and p.get("type", "tcp") == "tcp"),
        key=lambda p: (p.get("private") not in _HTTPS_PORTS and p.get("private") != 80, p["public"]),
    )
    if not ports:
        return None
    port = ports[0]
    scheme = "https" if port.get("private") in _HTTPS_PORTS else "http"
    host = f"[{node_address}]" if ":" in node_address and not node_address.startswith("[") else node_address
    return f"{scheme}://{host}:{port['public']}"
