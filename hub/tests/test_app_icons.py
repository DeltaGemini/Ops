# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's own favicon and app icons (OPS_APP_ICONS_DIR)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from ops_hub.app import create_apps
from ops_hub.config import Settings


def _web(make_state, tmp_path, icons=None) -> TestClient:
    web = tmp_path / "web"
    (web / "icons").mkdir(parents=True)
    (web / "index.html").write_text("<html>app</html>")
    (web / "favicon.svg").write_text("<svg>built-in</svg>")
    (web / "icons" / "ops-192.png").write_bytes(b"built-in 192")
    (web / "icons" / "ops-512.png").write_bytes(b"built-in 512")
    return TestClient(create_apps(make_state(web_dir=web, app_icons_dir=icons))[0])


def test_built_in_icons_without_a_folder(make_state, tmp_path):
    c = _web(make_state, tmp_path)
    assert c.get("/favicon.svg").text == "<svg>built-in</svg>"
    assert c.get("/icons/ops-192.png").content == b"built-in 192"


def test_own_icons_replace_the_built_in_ones(make_state, tmp_path):
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "favicon.svg").write_text("<svg>mine</svg>")
    (mine / "ops-192.png").write_bytes(b"my 192")
    (mine / "secret.txt").write_text("not an icon")
    c = _web(make_state, tmp_path, mine)
    r = c.get("/favicon.svg")
    assert r.text == "<svg>mine</svg>" and r.headers["content-type"].startswith("image/svg+xml")
    assert c.get("/icons/ops-192.png").content == b"my 192"
    # A size the owner didn't provide keeps the built-in icon.
    assert c.get("/icons/ops-512.png").content == b"built-in 512"
    # Only the known icon names are served from the folder.
    assert c.get("/secret.txt").text == "<html>app</html>"
    assert c.get("/icons/../secret.txt").text != "not an icon"


def test_setting_is_read_from_the_environment(tmp_path):
    pw = tmp_path / "pw"
    pw.write_text("x" * 20)
    s = Settings.from_env({"OPS_APP_ICONS_DIR": "/icons", "OPS_ADMIN_PASSWORD_FILE": str(pw)})
    assert str(s.app_icons_dir) == "/icons"
