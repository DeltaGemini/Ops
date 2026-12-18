# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import json
import threading
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from ops_hub import registry
from ops_hub import updates as updates_module
from ops_hub.app import create_apps
from ops_hub.registry import (
    Client,
    ImageRef,
    RegistryError,
    newer_tags,
    newer_versions,
    parse_ref,
    pick_platform,
)
from ops_hub.updates import SETTING, check_image, container_update, image_key

from .conftest import PASSWORD

D = {name: "sha256:" + (name * 64)[:64] for name in "abcdef0123456789"}


def test_parse_ref():
    assert parse_ref("nginx") == ImageRef("docker.io", "library/nginx", "latest")
    assert parse_ref("lscr.io/linuxserver/sonarr:4.0") == ImageRef("lscr.io", "linuxserver/sonarr", "4.0")
    assert parse_ref("localhost:5000/team/app:1") == ImageRef("localhost:5000", "team/app", "1")
    pinned = parse_ref(f"example/proxy:v0.5.0@{D['a']}")
    assert pinned == ImageRef("docker.io", "example/proxy", "v0.5.0", D["a"])
    assert pinned.name == "example/proxy:v0.5.0" and parse_ref("nginx:1.27").name == "nginx:1.27"
    assert parse_ref("index.docker.io/library/redis").registry == "docker.io"
    assert parse_ref("ghcr.io/example/app:0.3").name == "ghcr.io/example/app:0.3"
    for bad in ("", D["a"], "a" * 64, "Upper/Case", "x@sha256:short", "repo:bad tag"):
        assert parse_ref(bad) is None, bad


def test_newer_tags():
    tags = ["10.10", "10.11", "10.12", "10.13", "10.12.1", "latest", "10.14-rc1", "v10.20", "9.0"]
    assert newer_tags("10.11", tags) == ["10.13", "10.12"]
    assert newer_tags("10.11", tags, limit=1) == ["10.13"]
    assert newer_tags("10.12.0", tags) == ["10.12.1"]
    assert newer_tags("latest", tags) == []
    ls = ["4.0.14.2939-ls283", "4.0.14.2939-ls290", "4.0.15.2941-ls1", "4.0.14.2939", "develop-4.1.0.1-ls5"]
    assert newer_tags("4.0.14.2939-ls283", ls) == ["4.0.15.2941-ls1", "4.0.14.2939-ls290"]
    assert newer_tags("1.2-alpine", ["1.3", "1.3-alpine", "1.3-bookworm"]) == ["1.3-alpine"]
    assert newer_tags("v1.2.3", ["1.2.4", "v1.2.4"]) == ["v1.2.4"]
    assert newer_tags("20240101", ["20250101"]) == []  # dates aren't versions


def test_major_versions_are_separate():
    pg = [
        "14-vectorchord0.4.3-pgvectors0.2.0",
        "14-vectorchord0.4.3-pgvectors0.3.0",
        "17-vectorchord0.4.3-pgvectors0.3.0",
        "16-vectorchord0.4.3-pgvectors0.3.0",
    ]
    same, major = newer_versions("14-vectorchord0.4.3-pgvectors0.2.0", pg)
    assert same == ["14-vectorchord0.4.3-pgvectors0.3.0"]
    assert major == ["17-vectorchord0.4.3-pgvectors0.3.0", "16-vectorchord0.4.3-pgvectors0.3.0"]
    assert newer_versions("11.4.5", ["11.4.6", "11.8.10", "12.0.1"]) == (["11.8.10", "11.4.6"], ["12.0.1"])
    assert newer_versions("9", ["9", "10"]) == ([], ["10"])


def test_pick_platform():
    entries = [
        {"digest": D["a"], "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": D["b"], "platform": {"os": "linux", "architecture": "arm", "variant": "v6"}},
        {"digest": D["c"], "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
        {"digest": D["d"], "platform": {"os": "unknown", "architecture": "unknown"}},  # attestation
    ]
    assert pick_platform(entries, "arm64")["digest"] == D["c"]
    assert pick_platform(entries, "amd64")["digest"] == D["a"]
    assert pick_platform(entries, "arm")["digest"] == D["b"]  # no v7: the closest one
    assert pick_platform(entries, "riscv64") is None


class FakeRegistry:
    """Answers like a registry with anonymous token auth."""

    def __init__(self):
        self.repos: dict[str, dict] = {}  # "host/repo" → {"tags": {tag: digest}, "manifests": {digest: (type, body)}}
        self.calls: list[tuple[str, str]] = []

    def add(self, host, repo, tag, arches, version="1", extra_tags=(), variants=()):
        r = self.repos.setdefault(f"{host}/{repo}", {"tags": {}, "manifests": {}, "extra": []})
        entries, ids = [], {}
        for arch in arches:
            config = registry.hashlib.sha256(f"{repo}{tag}{arch}{version}config".encode()).hexdigest()
            body = json.dumps({"schemaVersion": 2, "config": {"digest": f"sha256:{config}"}}).encode()
            digest = "sha256:" + registry.hashlib.sha256(body).hexdigest()
            r["manifests"][digest] = (registry.MANIFEST_TYPES[0], body)
            entries.append({"digest": digest, "platform": {"os": "linux", "architecture": arch}})
            ids[arch] = {"manifest": digest, "config": f"sha256:{config}"}
        for arch, variant in variants:  # extra builds, such as amd64 v3
            config = registry.hashlib.sha256(f"{repo}{tag}{arch}{variant}{version}config".encode()).hexdigest()
            body = json.dumps({"schemaVersion": 2, "config": {"digest": f"sha256:{config}"}}).encode()
            digest = "sha256:" + registry.hashlib.sha256(body).hexdigest()
            r["manifests"][digest] = (registry.MANIFEST_TYPES[0], body)
            entries.append({"digest": digest, "platform": {"os": "linux", "architecture": arch, "variant": variant}})
            ids[f"{arch}/{variant}"] = {"manifest": digest, "config": f"sha256:{config}"}
        index = json.dumps({"schemaVersion": 2, "manifests": entries}).encode()
        idx = "sha256:" + registry.hashlib.sha256(index).hexdigest()
        r["manifests"][idx] = (registry.INDEX_TYPES[0], index)
        r["tags"][tag] = idx
        r["extra"] = list(extra_tags)
        for v in ids.values():
            v["index"] = idx
        return ids

    def open(self, url, method, headers, limit, private_ok=frozenset(), pool=None):
        parts = urllib.parse.urlsplit(url)
        self.calls.append((method, parts.path))
        if parts.hostname == "auth.example":
            q = urllib.parse.parse_qs(parts.query)
            return registry._Response(200, {}, json.dumps({"token": "t-" + q["scope"][0], "expires_in": 300}).encode())
        path = parts.path.removeprefix("/v2/")
        host = "docker.io" if parts.hostname == "registry-1.docker.io" else parts.hostname
        for key, r in self.repos.items():
            h, repo = key.split("/", 1)
            if h != host or not path.startswith(repo + "/"):
                continue
            if headers.get("Authorization") != f"Bearer t-repository:{repo}:pull":
                return registry._Response(
                    401, {"www-authenticate": 'Bearer realm="https://auth.example/token",service="reg"'}, b""
                )
            rest = path[len(repo) + 1 :]
            if rest.startswith("manifests/"):
                ref = rest.removeprefix("manifests/")
                digest = r["tags"].get(ref, ref)
                if digest not in r["manifests"]:
                    return registry._Response(404, {}, b"")
                media, body = r["manifests"][digest]
                hdrs = {"docker-content-digest": digest, "content-type": media}
                return registry._Response(200, hdrs, b"" if method == "HEAD" else body)
            if rest == "tags/list":
                tags = sorted(set(r["tags"]) | set(r["extra"]))
                q = urllib.parse.parse_qs(parts.query)
                start = int(q.get("last", ["-1"])[0]) + 1
                page = tags[start : start + 2]  # tiny pages to exercise pagination
                hdrs = {}
                if start + 2 < len(tags):
                    hdrs["link"] = f'</v2/{repo}/tags/list?n=2&last={start + 1}>; rel="next"'
                return registry._Response(200, hdrs, json.dumps({"name": repo, "tags": page}).encode())
        return registry._Response(404, {}, b"")


@pytest.fixture
def fake(monkeypatch):
    f = FakeRegistry()
    monkeypatch.setattr(registry, "_open", f.open)
    return f


def test_client_auth_resolve_and_tags(fake):
    ids = fake.add("ghcr.io", "example/app", "0.3", ["amd64", "arm64"], extra_tags=["0.2", "0.4", "0.3.1", "latest"])
    c = Client()
    ref = parse_ref("ghcr.io/example/app:0.3")
    top = c.head_digest(ref)
    assert top == ids["arm64"]["index"]
    assert c.resolve(ref, top, "arm64") == ids["arm64"]
    assert c.manifest_gets == 2  # index, then the arm64 manifest
    tags = c.tags(ref)
    assert sorted(tags) == ["0.2", "0.3", "0.3.1", "0.4", "latest"]
    assert newer_tags("0.3", tags) == ["0.4"]
    assert sum(1 for m, p in fake.calls if p == "/token") == 1  # token reused
    with pytest.raises(RegistryError, match="wasn't found"):
        c.head_digest(parse_ref("ghcr.io/example/app:9.9"))
    with pytest.raises(RegistryError, match="no image for linux/riscv64"):
        c.resolve(ref, top, "riscv64")


def test_other_variants_count_as_current(fake):
    """Docker can pull an amd64 v3 build where the CPU supports it: a
    container running that is up to date, not waiting for an update."""
    ids = fake.add("docker.io", "example/game", "latest", ["amd64", "arm64"], variants=[("amd64", "v3")])
    v3 = ids.pop("amd64/v3")
    c = Client()
    ref = parse_ref("example/game:latest")
    top = c.head_digest(ref)
    got = c.resolve(ref, top, "amd64")
    assert got["manifest"] == ids["amd64"]["manifest"]
    assert got["variants"] == [v3["manifest"], v3["config"]]
    assert "variants" not in c.resolve(ref, top, "arm64")

    images = {"docker.io/example/game:latest|amd64": check_image(c, ref, "amd64", {}, {})}
    assert set(images["docker.io/example/game:latest|amd64"]["ids"]) == {"index", "manifest", "config"}
    results = {"images": images}
    running = {"name": "game", "image": "example/game:latest", "image_id": v3["config"]}
    assert container_update(running, "amd64", results)["status"] == "current"
    old = {**running, "image_id": "sha256:" + "e" * 64}
    assert container_update(old, "amd64", results)["status"] == "update"


def _snapshot(arch, containers):
    return {"host": {"arch": arch}, "containers": containers}


def test_checker_end_to_end(state, admin, fake):
    old = fake.add("docker.io", "library/nginx", "1.27", ["amd64", "arm64"], version="old", extra_tags=["1.28", "1.26"])
    jelly = fake.add("docker.io", "jellyfin/jellyfin", "latest", ["amd64"])
    fake.add("ghcr.io", "example/ops-hub", "0.3", ["arm64"], version="new")
    state.db.add_node("node-a", "opsn_a")
    state.db.add_node("node-b", "opsn_b")
    state.db.set_snapshot(
        "node-a",
        _snapshot(
            "arm64",
            [
                # Current image, but a newer version tag exists.
                {"name": "web", "image": "nginx:1.27", "image_id": old["arm64"]["config"], "state": "running"},
                # The tag moved since this container's image was pulled.
                {"name": "ops", "image": "ghcr.io/example/ops-hub:0.3", "image_id": D["e"], "state": "running",
                 "labels": {"org.opencontainers.image.source": "https://github.com/example/ops"}},
                {"name": "stale", "image": D["f"], "image_id": D["f"], "state": "running"},
                {"name": "mine", "image": "nginx:1.27", "image_id": D["1"], "labels": {"ops.updates": "off"}},
                {"name": "local", "image": "home/built:dev", "image_id": D["2"], "state": "running"},
            ],
        ),
    )
    # containerd image store: the ID is the index digest.
    state.db.set_snapshot(
        "node-b",
        _snapshot("amd64", [{"name": "jellyfin", "image": "jellyfin/jellyfin", "image_id": jelly["amd64"]["index"]}]),
    )

    result = state.updates.check_once()
    images = result["images"]
    assert set(images) == {
        "docker.io/library/nginx:1.27|arm64",
        "ghcr.io/example/ops-hub:0.3|arm64",
        "docker.io/home/built:dev|arm64",
        "docker.io/jellyfin/jellyfin:latest|amd64",
    }
    assert images["docker.io/library/nginx:1.27|arm64"]["newer"] == ["1.28"]
    assert "wasn't found" in images["docker.io/home/built:dev|arm64"]["error"]
    first_gets = result["manifest_gets"]
    assert first_gets == 6  # index + platform manifest for each of the three found

    # Nothing changed: HEAD requests only, no manifest downloads.
    assert state.updates.check_once()["manifest_gets"] == 0

    data = admin.get("/api/v1/updates").json()
    by_name = {i["container"]: i for i in data["items"]}
    assert "mine" not in by_name
    assert by_name["ops"]["status"] == "update" and by_name["ops"]["source"] == "https://github.com/example/ops"
    assert by_name["stale"]["status"] == "untagged"
    assert by_name["web"]["status"] == "newer" and by_name["web"]["newer"] == ["1.28"]
    assert by_name["jellyfin"]["status"] == "current"
    assert by_name["local"]["status"] == "unknown" and "built locally" in by_name["local"]["error"]
    assert [i["container"] for i in data["items"]][:3] == ["ops", "stale", "web"]
    assert data["summary"]["waiting"] == 2 and data["summary"]["interval"] == 21600

    dash = admin.get("/api/v1/dashboard").json()
    assert dash["updates"]["waiting"] == 2  # a newer tag is shown, not counted
    web = next(c for n in dash["nodes"] for c in n["containers"] if c["name"] == "web")
    assert web["update"]["status"] == "newer"

    # A new image behind nginx:1.27: downloaded once more, then shown.
    fake.add("docker.io", "library/nginx", "1.27", ["amd64", "arm64"], version="newer", extra_tags=["1.28"])
    assert state.updates.check_once()["manifest_gets"] == 2
    assert next(i for i in admin.get("/api/v1/updates").json()["items"] if i["container"] == "web")["status"] == "update"


def test_one_head_per_tag_and_tokens_up_front(state, fake, monkeypatch):
    """An image used on arm64 and amd64 nodes is asked about once; the
    second repository on a registry gets its token without a 401 first."""
    fake.add("docker.io", "library/nginx", "latest", ["amd64", "arm64"])
    fake.add("docker.io", "library/redis", "latest", ["amd64", "arm64"])
    state.db.add_node("node-a", "opsn_a")
    state.db.add_node("node-b", "opsn_b")
    both = [{"name": "web", "image": "nginx", "image_id": D["1"]}, {"name": "kv", "image": "redis", "image_id": D["2"]}]
    state.db.set_snapshot("node-a", _snapshot("arm64", both))
    state.db.set_snapshot("node-b", _snapshot("amd64", both))
    monkeypatch.setattr(updates_module, "PER_REGISTRY", 1)  # one lane: the order of calls is known
    result = state.updates.check_once()
    assert len(result["images"]) == 4 and not any(e["error"] for e in result["images"].values())
    heads = [p for m, p in fake.calls if m == "HEAD"]
    # Once per image, not per architecture; the first repository is asked
    # twice (401, token, again), the second gets its token up front.
    assert heads == ["/v2/library/nginx/manifests/latest"] * 2 + ["/v2/library/redis/manifests/latest"]
    assert sum(1 for _, p in fake.calls if p == "/token") == 2


def test_parallel_check_and_progress(state, fake, monkeypatch):
    names = [f"app{i}" for i in range(9)]
    for n in names:
        fake.add("ghcr.io", f"example/{n}", "latest", ["amd64"])
    fake.add("docker.io", "library/nginx", "latest", ["amd64"])
    state.db.add_node("node-a", "opsn_a")
    containers = [{"name": n, "image": f"ghcr.io/example/{n}", "image_id": D["1"]} for n in names]
    containers.append({"name": "web", "image": "nginx", "image_id": D["2"]})
    state.db.set_snapshot("node-a", _snapshot("amd64", containers))

    lock = threading.Lock()
    busy: dict[str, int] = {}
    most: dict[str, int] = {}
    seen: list[tuple[int, int]] = []
    real = fake.open

    def slow_open(url, method, headers, limit, private_ok=frozenset(), pool=None):
        host = urllib.parse.urlsplit(url).hostname
        with lock:
            busy[host] = busy.get(host, 0) + 1
            most[host] = max(most.get(host, 0), busy[host])
            if state.updates.progress:
                seen.append(state.updates.progress)
        time.sleep(0.01)
        with lock:
            busy[host] -= 1
        return real(url, method, headers, limit, private_ok)

    monkeypatch.setattr(registry, "_open", slow_open)
    state.updates.running = True
    result = state.updates.check_once()
    assert state.updates.status()["progress"] == {"done": 10, "total": 10}
    state.updates.running = False
    assert state.updates.status()["progress"] is None
    assert list(result["images"]) == [f"ghcr.io/example/{n}:latest|amd64" for n in names] + [
        "docker.io/library/nginx:latest|amd64"]
    assert not any(e["error"] for e in result["images"].values())
    assert most["ghcr.io"] == updates_module.PER_REGISTRY  # two at once, never more
    assert seen[0] == (0, 10) and seen[-1][1] == 10


def test_check_now(state, admin, make_state):
    r = admin.post("/api/v1/updates/check")
    assert r.status_code == 202 and r.json()["started"] is True
    state.updates.running = False
    assert admin.post("/api/v1/updates/check").status_code == 429  # within a minute

    standby = make_state(role="standby")
    assert not standby.writable  # a standby never contacts registries
    web = TestClient(create_apps(standby)[0])
    assert web.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    assert web.post("/api/v1/updates/check").status_code == 409
    assert web.get("/api/v1/updates").json()["summary"]["running"] is False


def test_standby_shows_the_primarys_results(state, make_state, tmp_path):
    from ops_hub.db import Database

    standby_db = Database(tmp_path / "standby.db")
    state.db.add_node("node-a", "opsn_a")
    state.db.set_setting(SETTING, {"checked_at": 1000.0, "images": {}})
    standby_db.import_setup(state.db.export_setup())
    assert standby_db.get_setting(SETTING)["checked_at"] == 1000.0


def test_container_update_without_results():
    c = {"image": "nginx:1.27", "image_id": D["a"]}
    assert container_update(c, "amd64", {})["status"] == "unchecked"
    assert container_update({"image": "Bad Ref"}, "amd64", {}) is None
    key = image_key(parse_ref("nginx:1.27"), "amd64")
    pinned = {"image": f"nginx:1.27@{D['b']}", "image_id": ""}
    results = {"images": {key: {"ids": {"index": D["b"], "manifest": D["c"], "config": D["d"]}, "newer": []}}}
    assert container_update(pinned, "amd64", results)["status"] == "current"  # by the pinned digest
    results["images"][key]["major"] = ["2.0"]
    u = container_update(pinned, "amd64", results)
    assert (u["status"], u["major"]) == ("major", ["2.0"])  # shown, not counted as waiting
    results["images"][key]["newer"] = ["1.28"]
    assert container_update(pinned, "amd64", results)["status"] == "newer"


def test_update_interval_setting():
    from ops_hub.config import ConfigError, Settings

    assert Settings.from_env({}).update_interval == 21600
    assert Settings.from_env({"OPS_UPDATE_INTERVAL": "off"}).update_interval == 0
    assert Settings.from_env({"OPS_UPDATE_INTERVAL": "86400"}).update_interval == 86400
    for bad in ("60", "x", "9999999"):
        with pytest.raises(ConfigError, match="OPS_UPDATE_INTERVAL"):
            Settings.from_env({"OPS_UPDATE_INTERVAL": bad})
