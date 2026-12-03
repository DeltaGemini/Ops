# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ops_hub.app import create_apps
from ops_hub.config import ConfigError, Settings
from ops_hub.discovery import service_for
from ops_hub.icons import container_icon, node_icon, valid_ref

from .conftest import PASSWORD


def test_default_container_icons():
    def icon(image, labels=None):
        service = service_for(image, labels)
        from ops_hub.discovery import image_repository

        return container_icon({"labels": labels or {}}, service.icon if service else None, image_repository(image))

    assert icon("lscr.io/linuxserver/sonarr:4") == "sonarr"
    assert icon("adguard/adguardhome:latest") == "adguard-home"
    assert icon("pihole/pihole") == "pi-hole"
    assert icon("ghcr.io/example/ops-hub:0.3") is None  # no icon of its own: a letter
    assert icon("ghcr.io/example/something-server:1") == "something"
    assert icon("lscr.io/linuxserver/sonarr", {"ops.icon": "MDI-Television"}) == "mdi-television"
    assert icon("lscr.io/linuxserver/sonarr", {"ops.icon": "../x"}) == "sonarr"


def test_default_node_icons():
    assert node_icon("Debian GNU/Linux 13 (trixie)") == "sh-debian"
    assert node_icon("CachyOS Linux") == "sh-cachyos"
    assert node_icon("Some Linux") == "linux"
    assert node_icon(None) is None


def test_refs():
    assert valid_ref("sh-immich.svg") == "sh-immich.svg"
    assert valid_ref("https://example.com/x.png") is None
    assert valid_ref("") is None


def test_icon_cdn_setting():
    assert Settings.from_env({}).icon_cdn == "https://cdn.jsdelivr.net"
    assert Settings.from_env({"OPS_ICON_CDN": "off"}).icon_cdn is None
    assert Settings.from_env({"OPS_ICON_CDN": "https://icons.example.internal/"}).icon_cdn == (
        "https://icons.example.internal"
    )
    for bad in ("http://cdn.example.com", "https://cdn.example.com/path", "cdn.example.com"):
        with pytest.raises(ConfigError):
            Settings.from_env({"OPS_ICON_CDN": bad})


def test_csp_allows_only_the_icon_cdn(make_state):
    web = TestClient(create_apps(make_state(icon_cdn="https://cdn.example.com"))[0])
    csp = web.get("/api/v1/health").headers["content-security-policy"]
    assert "img-src 'self' data: https://cdn.example.com;" in csp
    assert "connect-src 'self' https://cdn.example.com;" in csp
    assert "script-src 'self';" in csp
    off = TestClient(create_apps(make_state(icon_cdn=None))[0]).get("/api/v1/health")
    assert "cdn" not in off.headers["content-security-policy"]


def test_dashboard_carries_icons(make_state):
    state = make_state()
    state.db.add_node("node-a", "opsn_key", "192.0.2.10")
    state.db.set_snapshot(
        "node-a",
        {
            "host": {"os": "Debian GNU/Linux 13"},
            "containers": [{"id": "1", "name": "sonarr", "image": "lscr.io/linuxserver/sonarr:4", "state": "running"}],
        },
    )
    web = TestClient(create_apps(state)[0])
    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    data = web.get("/api/v1/dashboard").json()
    node = data["nodes"][0]
    assert node["icon"] == "sh-debian" and node["containers"][0]["icon"] == "sonarr"
    assert data["hub"]["icon_cdn"] == "https://cdn.jsdelivr.net"
    assert "icon_cdn" not in web.get("/api/v1/hub").json()


def test_layout_keeps_links_and_icon_overrides(admin):
    layout = {
        "version": 1,
        "groups": [{"id": "g1", "title": "Links", "items": ["link:router"]}],
        "hidden": [],
        "overrides": {"node:node-a": {"icon": "mdi-server"}},
        "links": {"link:router": {"title": "Router", "url": "http://192.0.2.1/", "icon": "mdi-router"}},
    }
    r = admin.put("/api/v1/layout", json=layout)
    assert r.status_code == 200, r.text
    got = admin.get("/api/v1/dashboard").json()["layout"]
    assert got["links"]["link:router"]["icon"] == "mdi-router"
    assert got["overrides"]["node:node-a"]["icon"] == "mdi-server"

    for bad in (
        {"title": "x", "url": "javascript:alert(1)"},
        {"title": "x", "url": "http://user:pw@192.0.2.1/"},
        {"title": "", "url": "http://192.0.2.1/"},
        {"title": "x", "url": "http://192.0.2.1/", "icon": "../../x"},
    ):
        assert admin.put("/api/v1/layout", json={**layout, "links": {"link:x": bad}}).status_code == 422
    assert admin.put("/api/v1/layout", json={**layout, "links": {"bad key": layout["links"]["link:router"]}}).status_code == 422


def test_old_layouts_gain_an_empty_link_list(admin, state):
    state.db.set_setting("layout", {"version": 1, "groups": [], "hidden": [], "overrides": {}})
    assert admin.get("/api/v1/layout").json()["links"] == {}
