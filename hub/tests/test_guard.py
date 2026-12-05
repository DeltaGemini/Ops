# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sessions that can be ended, reverse proxies, body limits and the
cross-site check."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ops_hub import guard
from ops_hub.app import create_apps
from ops_hub.config import ConfigError, Settings

from .conftest import PASSWORD


def _login(client: TestClient, **headers) -> None:
    r = client.post("/api/v1/auth/login", json={"password": PASSWORD}, headers=headers)
    assert r.status_code == 200, r.text


def test_logout_ends_the_session_on_the_hub(web):
    _login(web)
    cookie = web.cookies.get("ops_session")
    assert web.post("/api/v1/auth/logout").status_code == 200
    # A copy of the old cookie no longer works.
    assert web.get("/api/v1/auth/me", cookies={"ops_session": cookie}).status_code == 401


def test_sign_out_everywhere(state):
    one, two = TestClient(create_apps(state)[0]), TestClient(create_apps(state)[0])
    _login(one)
    _login(two)
    assert one.post("/api/v1/auth/logout-all").status_code == 200
    assert two.get("/api/v1/auth/me").status_code == 401
    assert one.get("/api/v1/auth/me").status_code == 401


def test_changing_the_password_ends_sessions(state, admin, tmp_path):
    assert admin.get("/api/v1/auth/me").status_code == 200
    state.settings.admin_password_file.write_text("a whole new password\n")
    assert admin.get("/api/v1/auth/me").status_code == 401


def test_client_address_behind_a_trusted_proxy():
    proxies = guard.parse_networks("10.0.0.0/8, 192.0.2.1")
    scope = {"client": ("192.0.2.1", 1234), "headers": [(b"x-forwarded-for", b"203.0.113.9, 10.1.2.3")]}
    assert guard.client_address(scope, proxies) == "203.0.113.9"
    # A caller that isn't a trusted proxy can't claim another address.
    assert guard.client_address({**scope, "client": ("198.51.100.7", 1)}, proxies) == "198.51.100.7"
    assert guard.client_address(scope, ()) == "192.0.2.1"
    scope["headers"].append((b"x-forwarded-proto", b"https"))
    assert guard.scheme(scope, proxies) == "https" and guard.scheme(scope, ()) != "https"


def test_secure_cookie_behind_a_tls_proxy(make_state):
    state = make_state(cookie_secure="on")
    web = TestClient(create_apps(state)[0])
    r = web.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert "secure" in r.headers["set-cookie"].lower()


def test_settings_from_env():
    s = Settings.from_env({"OPS_TRUSTED_PROXIES": "192.0.2.0/24", "OPS_COOKIE_SECURE": "on",
                           "OPS_ALLOWED_ORIGINS": "https://ops.example.internal"})
    assert s.trusted_proxies and s.cookie_secure == "on" and s.allowed_origins == ("https://ops.example.internal",)
    for bad in ({"OPS_TRUSTED_PROXIES": "not-an-ip"}, {"OPS_COOKIE_SECURE": "maybe"},
                {"OPS_ALLOWED_ORIGINS": "javascript:alert(1)"}):
        with pytest.raises(ConfigError):
            Settings.from_env(bad)


def test_big_bodies_are_refused_before_reading(web, admin):
    r = web.post("/api/v1/auth/login", content=b"x" * 10_000, headers={"content-type": "application/json"})
    assert r.status_code == 413
    # Without a length (chunked), counted as it arrives.
    def chunks():
        for _ in range(40):
            yield b"x" * 32 * 1024
    r = admin.put("/api/v1/layout", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_agent_endpoint_body_limit(agent_client):
    r = agent_client.post("/worker/v1/poll", content=b"x" * (3 * 1024 * 1024))
    assert r.status_code == 413


def test_changes_from_other_origins_are_refused(admin):
    assert admin.post("/api/v1/updates/check", headers={"origin": "http://testserver:8081"}).status_code == 403
    assert admin.post("/api/v1/updates/check", headers={"origin": "null"}).status_code == 403
    assert admin.post("/api/v1/alerts/test", headers={"sec-fetch-site": "same-site"}).status_code == 403
    # Login from another site is refused too.
    assert admin.post("/api/v1/auth/login", json={"password": PASSWORD},
                      headers={"origin": "https://evil.example"}).status_code == 403
    # The dashboard's own origin, and reads, are fine.
    assert admin.post("/api/v1/auth/logout", headers={"origin": "http://testserver"}).status_code == 200
    assert admin.get("/api/v1/health", headers={"origin": "https://evil.example"}).status_code == 200


def test_allowed_origins_and_forwarded_host(make_state):
    state = make_state(allowed_origins=("https://ops.example.internal",))
    web = TestClient(create_apps(state)[0])
    _login(web, origin="https://ops.example.internal")
    scope = {"client": ("192.0.2.1", 1), "headers": [(b"host", b"hub:8080"), (b"x-forwarded-host", b"ops.example.internal")]}
    assert guard.host(scope, guard.parse_networks("192.0.2.1")) == "ops.example.internal"
    assert guard.host(scope, ()) == "hub:8080"


def test_device_tokens_skip_the_origin_check(admin):
    # No session cookie and a bearer token: not a browser, so no origin check
    # (the token itself is checked as before).
    admin.cookies.clear()
    r = admin.post("/api/v1/updates/check", headers={"origin": "https://elsewhere.example", "authorization": "Bearer x"})
    assert r.status_code == 401
