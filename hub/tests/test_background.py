# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from ops_hub import background

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 32


def test_upload_serve_and_remove(state, admin):
    assert admin.get("/api/v1/dashboard").json()["background"] is None
    assert admin.get("/api/v1/background").status_code == 404

    r = admin.put("/api/v1/background", content=PNG, headers={"content-type": "image/png"})
    assert r.status_code == 200, r.text
    version = r.json()["version"]
    assert admin.get("/api/v1/dashboard").json()["background"] == {"version": version, "opacity": 0.25}
    img = admin.get(f"/api/v1/background?v={version}")
    assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"
    assert "immutable" in img.headers["cache-control"]

    assert admin.put("/api/v1/background/opacity", json={"opacity": 0.6}).status_code == 200
    assert admin.get("/api/v1/dashboard").json()["background"]["opacity"] == 0.6
    assert admin.put("/api/v1/background/opacity", json={"opacity": 2}).status_code == 422

    assert admin.put("/api/v1/background", content=WEBP).json()["mime"] == "image/webp"
    assert admin.delete("/api/v1/background").status_code == 200
    assert admin.get("/api/v1/dashboard").json()["background"] is None


def test_only_real_images_within_the_limit(state, admin):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    assert admin.put("/api/v1/background", content=svg, headers={"content-type": "image/png"}).status_code == 422
    assert admin.put("/api/v1/background", content=b"").status_code == 422
    big = PNG + b"\x00" * background.MAX_BYTES
    assert admin.put("/api/v1/background", content=big).status_code == 413


def test_background_travels_with_the_setup(state, tmp_path):
    from ops_hub.db import Database

    background.store(state.db, PNG)
    standby = Database(tmp_path / "standby.db")
    standby.import_setup(state.db.export_setup())
    assert background.load(standby)[0] == PNG
    standby.close()


def test_needs_login(state, web):
    assert web.get("/api/v1/background").status_code == 401
    assert web.put("/api/v1/background", content=PNG).status_code == 401


def test_only_changed_settings_are_sent(state, tmp_path):
    from ops_hub.db import Database

    background.store(state.db, PNG * 100)
    standby = Database(tmp_path / "standby.db")
    standby.import_setup(state.db.export_setup())
    state.db.set_setting("image_updates", {"checked_at": 1.0, "images": {}})

    setup = state.db.export_setup(standby.setting_digests())
    assert list(setup["settings"]) == ["image_updates"]
    assert setup["kept"] and all(k != "image_updates" for k in setup["kept"])
    standby.import_setup(setup)
    assert background.load(standby)[0] == PNG * 100
    assert standby.get_setting("image_updates") == {"checked_at": 1.0, "images": {}}
    assert standby.setup_version() == state.db.setup_version()

    # A setting the standby doesn't have can't be kept.
    import pytest

    with pytest.raises(ValueError):
        Database(tmp_path / "empty.db").import_setup({**setup, "settings": {}})
    standby.close()
