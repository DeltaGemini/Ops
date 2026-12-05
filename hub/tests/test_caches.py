# SPDX-License-Identifier: AGPL-3.0-or-later
"""The setup version and build_nodes() caches follow every change."""

from __future__ import annotations

import time

from ops_hub.dashboard import build_nodes


def _snap(state, name, image="nginx:1.27"):
    state.db.set_snapshot(name, {"collected_at": time.time(), "host": {"arch": "amd64"}, "containers": [
        {"id": "1", "name": "web", "image": image, "state": "running", "status": "Up", "labels": {}, "ports": []}]})


def test_setup_version_follows_changes(state):
    db = state.db
    first = db.setup_version()
    assert db.setup_version() == first
    db.set_setting("layout", {"x": 1})
    second = db.setup_version()
    assert second != first
    db.add_node("node-a", "key-a")
    third = db.setup_version()
    assert third != second
    # Live data isn't part of the setup.
    _snap(state, "node-a")
    db.touch_node("node-a")
    assert db.setup_version() == third
    db.set_node_prefs("node-a", {"size": "l"})
    assert db.setup_version() != third
    # The cached value is the same hash a fresh look gives.
    assert db.setup_version() == db._hash_setup()


def test_build_nodes_follows_snapshots_and_settings(state):
    state.db.add_node("node-a", "key-a")
    _snap(state, "node-a")
    [n] = build_nodes(state, with_widgets=False)
    assert n["containers"][0]["image"] == "nginx:1.27"
    assert n["containers"][0]["update"]["status"] == "unchecked"
    # A copy each time: changing one doesn't change the next.
    n["containers"][0]["image"] = "changed"
    assert build_nodes(state, with_widgets=False)[0]["containers"][0]["image"] == "nginx:1.27"
    time.sleep(0.001)
    _snap(state, "node-a", image="nginx:1.28")
    assert build_nodes(state, with_widgets=False)[0]["containers"][0]["image"] == "nginx:1.28"
    state.db.set_setting("image_updates", {"images": {"docker.io/library/nginx:1.28|amd64": {
        "image": "nginx:1.28", "ids": {"manifest": "sha256:" + "a" * 64}, "newer": [], "major": []}}})
    assert build_nodes(state, with_widgets=False)[0]["containers"][0]["update"]["status"] != "unchecked"
    state.db.set_node_address("node-a", "192.0.2.10")
    assert build_nodes(state, with_widgets=False)[0]["address"] == "192.0.2.10"
    state.db.remove_node("node-a")
    assert build_nodes(state, with_widgets=False) == [] and not state.node_cache
