# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import contextlib
from pathlib import Path

import anyio.from_thread
import pytest
from fastapi.testclient import TestClient

from ops_hub import exploited, jobs, safety
from ops_hub.app import create_apps
from ops_hub.config import Settings
from ops_hub.state import HubState

PASSWORD = "correct horse battery staple"


@pytest.fixture
def make_state(tmp_path: Path):
    def _make(**overrides) -> HubState:
        pw = tmp_path / "admin_password"
        pw.write_text(PASSWORD + "\n")
        # Self-signed dashboard TLS keeps the plain-HTTP finding out of tests
        # that count findings; test_webtls covers it.
        settings = Settings(data_dir=tmp_path / "data", admin_password_file=pw, **{"web_tls": "self-signed", **overrides})
        return HubState.create(settings)

    return _make


@pytest.fixture
def state(make_state) -> HubState:
    return make_state()


@pytest.fixture
def apps(state):
    return create_apps(state)


@pytest.fixture
def web(apps) -> TestClient:
    return TestClient(apps[0])


@pytest.fixture
def agent_client(apps) -> TestClient:
    return TestClient(apps[1])


@pytest.fixture
def admin(web: TestClient) -> TestClient:
    r = web.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    return web


@pytest.fixture(autouse=True)
def no_lookups(monkeypatch):
    """Updates settle at once, and nothing asks a registry or GitHub."""
    monkeypatch.setattr(jobs, "STABLE_FOR", 0.0)
    monkeypatch.setattr(safety, "look_up", lambda *_: {"from": None, "to": None, "breaking": [], "retry": False})
    monkeypatch.setattr(exploited, "refresh", lambda *_: None)


@contextlib.contextmanager
def steady_loop(client: TestClient):
    """Run every request of `client` on one event loop for the duration.

    Without this the test client gives each request its own short-lived
    loop, so a background task a request starts (an update job) is
    cancelled when that request's loop shuts down. The hub itself runs on
    one loop."""
    with anyio.from_thread.start_blocking_portal(**client.async_backend) as portal:
        client.portal = portal
        try:
            yield client
        finally:
            client.portal = None
