# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ops_hub.app import create_apps
from ops_hub.config import Settings
from ops_hub.state import HubState

PASSWORD = "correct horse battery staple"


@pytest.fixture
def make_state(tmp_path: Path):
    def _make(**overrides) -> HubState:
        pw = tmp_path / "admin_password"
        pw.write_text(PASSWORD + "\n")
        settings = Settings(data_dir=tmp_path / "data", admin_password_file=pw, **overrides)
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
