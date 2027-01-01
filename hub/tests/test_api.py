# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from fastapi.testclient import TestClient

from ops_hub.app import create_apps
from tests.conftest import PASSWORD


def test_public_endpoints(web):
    assert web.get("/api/v1/health").json() == {"status": "ok"}
    hub = web.get("/api/v1/hub").json()
    assert hub["role"] == "primary" and hub["writable"] is True and hub["term"] == 1


def test_security_headers(web):
    r = web.get("/api/v1/health")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_login_required(web):
    for path in ["/api/v1/dashboard", "/api/v1/layout", "/api/v1/nodes", "/api/v1/themes", "/api/v1/auth/me"]:
        assert web.get(path).status_code == 401, path


def test_login_and_logout(web):
    assert web.post("/api/v1/auth/login", json={"password": "nope"}).status_code == 401
    r = web.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=" in cookie
    assert web.get("/api/v1/auth/me").status_code == 200
    web.post("/api/v1/auth/logout")
    assert web.get("/api/v1/auth/me").status_code == 401


def test_login_without_remember_sets_a_browser_session_cookie(web):
    r = web.post("/api/v1/auth/login", json={"password": PASSWORD, "remember": False})
    assert r.status_code == 200
    assert "max-age" not in r.headers["set-cookie"].lower()
    assert web.get("/api/v1/auth/me").status_code == 200


def test_session_renews_while_used(web, state):
    import time as _time

    from ops_hub.security import SESSION_COOKIE

    old = state.sessions.issue(now=_time.time() - 2 * 86400)
    web.cookies.set(SESSION_COOKIE, old)
    r = web.get("/api/v1/auth/me")
    assert r.status_code == 200
    assert SESSION_COOKIE in r.headers.get("set-cookie", "")
    # A fresh session isn't renewed on every request.
    r = web.get("/api/v1/auth/me")
    assert "set-cookie" not in r.headers


def test_login_throttle(web):
    for _ in range(5):
        assert web.post("/api/v1/auth/login", json={"password": "nope"}).status_code == 401
    # Locked out, even with the right password.
    assert web.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 429


def test_no_password_configured(make_state):
    state = make_state()
    state.password.path = None
    web = TestClient(create_apps(state)[0])
    assert web.post("/api/v1/auth/login", json={"password": "x"}).status_code == 503


def test_forged_cookie_rejected(web):
    web.cookies.set("ops_session", "eyJzdWIiOiJhZG1pbiIsImV4cCI6OTk5OTk5OTk5OX0.forged")
    assert web.get("/api/v1/auth/me").status_code == 401


def test_layout_roundtrip(admin):
    layout = {
        "version": 1,
        "groups": [{"id": "media", "title": "Media", "items": ["container:node-a/jellyfin"]}],
        "hidden": ["container:node-a/socket-proxy"],
        "overrides": {"container:node-a/jellyfin": {"title": "Films", "size": "m"}},
    }
    r = admin.put("/api/v1/layout", json=layout)
    assert r.status_code == 200, r.text
    got = admin.get("/api/v1/layout").json()
    assert got["groups"][0]["items"] == ["container:node-a/jellyfin"]
    assert got["overrides"]["container:node-a/jellyfin"] == {"title": "Films", "size": "m"}
    assert admin.get("/api/v1/dashboard").json()["layout"]["hidden"] == ["container:node-a/socket-proxy"]


def test_layout_validation(admin):
    bad_url = {"overrides": {"k": {"url": "javascript:alert(1)"}}}
    assert admin.put("/api/v1/layout", json=bad_url).status_code == 422
    assert admin.put("/api/v1/layout", json={"groups": [{"id": "", "items": []}]}).status_code == 422
    for columns in (0, 9, 2.5):
        body = {"groups": [{"id": "a", "columns": columns, "items": []}]}
        assert admin.put("/api/v1/layout", json=body).status_code == 422


def test_section_columns(admin):
    body = {"groups": [{"id": "a", "title": "A", "columns": 3, "items": []}, {"id": "b", "items": []}]}
    assert admin.put("/api/v1/layout", json=body).status_code == 200
    groups = admin.get("/api/v1/layout").json()["groups"]
    assert groups[0]["columns"] == 3
    assert groups[1].get("columns") is None


def test_theme(admin):
    ids = [t["id"] for t in admin.get("/api/v1/themes").json()]
    assert {"light", "dark", "jefferies", "occupation", "collective", "island", "vaporwave", "sortie"} <= set(ids)
    assert admin.get("/api/v1/dashboard").json()["theme"] == "dark"
    assert admin.put("/api/v1/theme", json={"theme": "light"}).status_code == 200
    assert admin.get("/api/v1/dashboard").json()["theme"] == "light"
    assert admin.put("/api/v1/theme", json={"theme": "nope"}).status_code == 404


def test_density(admin):
    assert admin.get("/api/v1/dashboard").json()["density"] == "auto"
    assert admin.put("/api/v1/density", json={"density": "compact"}).status_code == 200
    assert admin.get("/api/v1/dashboard").json()["density"] == "compact"
    assert admin.put("/api/v1/density", json={"density": "tiny"}).status_code == 422


def test_custom_theme_loaded_and_sanitised(make_state, tmp_path):
    themes = tmp_path / "themes"
    themes.mkdir()
    (themes / "amber.json").write_text(
        '{"label": "Amber", "tokens": {"color-bg": "#000", "color-accent": "red;} body{display:none"}}'
    )
    (themes / "dark.json").write_text('{"label": "Shadowing a built-in"}')
    state = make_state(themes_dir=themes)
    web = TestClient(create_apps(state)[0])
    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    custom = [t for t in web.get("/api/v1/themes").json() if not t["builtin"]]
    assert [t["id"] for t in custom] == ["amber"]
    assert custom[0]["tokens"] == {"color-bg": "#000"}


def test_standby_is_read_only(make_state):
    state = make_state(role="standby")
    web = TestClient(create_apps(state)[0])
    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert web.get("/api/v1/hub").json()["writable"] is False
    assert web.get("/api/v1/dashboard").status_code == 200
    assert web.put("/api/v1/layout", json={}).status_code == 409
    assert web.put("/api/v1/theme", json={"theme": "light"}).status_code == 409


def test_patch_node_address(admin, state):
    state.db.add_node("node-a", "opsn_key")
    assert admin.patch("/api/v1/nodes/node-a", json={"address": "192.0.2.10"}).status_code == 200
    assert admin.get("/api/v1/nodes").json()[0]["address"] == "192.0.2.10"
    assert admin.patch("/api/v1/nodes/missing", json={"address": "x"}).status_code == 404


def test_openapi_published(web):
    spec = web.get("/api/v1/openapi.json").json()
    assert "/api/v1/dashboard" in spec["paths"]


def test_framework_telemetry_disabled(apps):
    for app in apps:
        cfg = app._telemetry
        assert not any(cfg[k] for k in ("tracing", "metrics", "logs", "operation_spans", "auto_configure"))


def test_telemetry_stays_off_even_if_environment_asks(monkeypatch, make_state):
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://192.0.2.99:4318")
    for app in create_apps(make_state()):
        assert app._telemetry["auto_configure"] is False
