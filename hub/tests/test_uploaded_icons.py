# SPDX-License-Identifier: AGPL-3.0-or-later
"""Icons the owner uploads."""

from __future__ import annotations

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 32


def test_upload_list_serve_delete(admin):
    r = admin.post("/api/v1/icons/uploaded?name=My%20Router.png", content=PNG)
    assert r.status_code == 200, r.text
    ref = r.json()["ref"]
    assert ref.startswith("up-") and r.json()["name"] == "My Router"
    assert admin.post("/api/v1/icons/uploaded", content=WEBP).status_code == 200
    icons = admin.get("/api/v1/icons/uploaded").json()["icons"]
    assert len(icons) == 2 and "data" not in icons[0]
    got = admin.get(f"/api/v1/icons/uploaded/{ref[3:]}")
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    # The same file again is the same icon.
    assert admin.post("/api/v1/icons/uploaded", content=PNG).json()["ref"] == ref
    assert admin.delete(f"/api/v1/icons/uploaded/{ref[3:]}").status_code == 200
    assert admin.get(f"/api/v1/icons/uploaded/{ref[3:]}").status_code == 404


def test_upload_refuses_other_files(admin, web):
    assert admin.post("/api/v1/icons/uploaded", content=b"<svg onload=alert(1)>").status_code == 422
    assert admin.post("/api/v1/icons/uploaded", content=b"\xff\xd8\xff" + b"0" * 10).status_code == 422
    assert admin.post("/api/v1/icons/uploaded", content=PNG + b"0" * 300_000).status_code == 413
    assert admin.get("/api/v1/icons/uploaded/../../x").status_code == 404
    web.cookies.clear()
    assert web.post("/api/v1/icons/uploaded", content=PNG).status_code in (401, 403)


def test_tiles_take_the_strip_size_and_uploaded_icons(admin):
    ref = admin.post("/api/v1/icons/uploaded", content=PNG).json()["ref"]
    layout = admin.get("/api/v1/layout").json()
    layout["overrides"] = {"node:node-x": {"size": "strip", "icon": ref}}
    r = admin.put("/api/v1/layout", json=layout)
    assert r.status_code == 200, r.text
