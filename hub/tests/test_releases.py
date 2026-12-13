# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import json

import pytest

from ops_hub import registry, releases
from ops_hub.releases import ReleaseNotes, current_version, github_repo, select
from ops_hub.updates import SETTING, image_key


def rel(tag, **extra):
    return {"tag_name": tag, "name": tag, "body": f"notes for {tag}", "html_url": f"https://github.com/o/r/releases/tag/{tag}", **extra}


RELEASES = [rel("v1.4.0"), rel("v1.4.0-rc1", prerelease=True), rel("v1.3.2"), rel("v1.3.1"), rel("v1.3.0"), rel("v1.2.0")]


def test_github_repo():
    assert github_repo("https://github.com/example/app") == ("example", "app")
    assert github_repo("https://github.com/example/app.git") == ("example", "app")
    assert github_repo("https://github.com/example/app/tree/main") == ("example", "app")
    assert github_repo("https://gitlab.example.internal/a/b") is None
    assert github_repo(None) is None


def test_select():
    tags = lambda rs: [r["tag_name"] for r in rs]  # noqa: E731
    chosen, known = select(RELEASES, "1.3.1")
    assert known and tags(chosen) == ["v1.4.0", "v1.3.2"]  # pre-releases left out
    chosen, known = select(RELEASES, "1.3.1-ls12")  # build suffix: compared by number
    assert known and tags(chosen) == ["v1.4.0", "v1.3.2"]
    chosen, known = select(RELEASES, "1.4.0")
    assert known and chosen == []
    chosen, known = select(RELEASES, None)
    assert not known and len(chosen) == 5
    chosen, known = select(RELEASES, "nightly-abc")
    assert not known


def test_current_version():
    labels = {"labels": {"org.opencontainers.image.version": "4.0.14-ls283"}}
    assert current_version(labels, {"tag": "latest", "status": "update"}) == "4.0.14-ls283"
    assert current_version({}, {"tag": "1.27", "status": "newer"}) == "1.27"
    assert current_version({}, {"tag": "1.27", "status": "update"}) is None  # the tag moved on
    assert current_version({}, {"tag": "latest", "status": "current"}) is None


class FakeGitHub:
    def __init__(self, status=200, body=None, headers=None):
        self.status, self.body, self.headers, self.calls = status, body, headers or {}, []

    def open(self, url, method, headers, limit):
        self.calls.append(url)
        assert url.startswith("https://api.github.com/repos/")
        assert "Authorization" not in headers
        return registry._Response(self.status, self.headers, json.dumps(self.body).encode())


def test_fetch_and_cache(monkeypatch):
    fake = FakeGitHub(body=RELEASES)
    monkeypatch.setattr(registry, "_open", fake.open)
    notes = ReleaseNotes()
    c = {"labels": {}}
    u = {"source": "https://github.com/o/r", "tag": "1.3.0", "status": "newer"}
    out = notes.for_container(c, u)
    assert out["current_known"] and [r["tag"] for r in out["releases"]] == ["v1.4.0", "v1.3.2", "v1.3.1"]
    assert out["releases_url"] == "https://github.com/o/r/releases"
    notes.for_container(c, u)
    assert len(fake.calls) == 1  # cached
    long = [rel("v2.0.0", body="x" * (releases.MAX_BODY + 5))]
    fake.body = long
    out = ReleaseNotes().for_container(c, {**u, "source": "https://github.com/o/r2"})
    assert out["releases"][0]["truncated"] and len(out["releases"][0]["body"]) == releases.MAX_BODY


@pytest.mark.parametrize(
    "status,headers,message",
    [
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1798888400"}, "hourly limit"),
        (404, {}, "wasn't found on GitHub"),
        (500, {}, "GitHub answered 500"),
    ],
)
def test_fetch_errors(monkeypatch, status, headers, message):
    monkeypatch.setattr(registry, "_open", FakeGitHub(status, {}, headers).open)
    out = ReleaseNotes().for_container({}, {"source": "https://github.com/o/r", "tag": "1", "status": "newer"})
    assert message in out["error"] and out["releases"] == []


def test_not_github():
    out = ReleaseNotes().for_container({}, {"source": "https://example.internal/app"})
    assert "only be shown for projects on GitHub" in out["error"]
    assert "doesn't say" in ReleaseNotes().for_container({}, {"source": None})["error"]


def test_notes_endpoint(state, admin, monkeypatch):
    monkeypatch.setattr(registry, "_open", FakeGitHub(body=RELEASES).open)
    state.db.add_node("node-a", "opsn_a")
    image = "ghcr.io/o/r:1.3.1"
    state.db.set_snapshot(
        "node-a",
        {
            "host": {"arch": "amd64"},
            "containers": [
                {"name": "app", "image": image, "image_id": "sha256:" + "a" * 64,
                 "labels": {"org.opencontainers.image.source": "https://github.com/o/r"}},
            ],
        },
    )
    key = image_key(registry.parse_ref(image), "amd64")
    ids = {"index": "sha256:" + "a" * 64, "manifest": None, "config": None}
    state.db.set_setting(SETTING, {"checked_at": 1, "images": {key: {"ids": ids, "newer": ["1.4.0"], "major": []}}})
    r = admin.get("/api/v1/updates/notes", params={"key": "container:node-a/app"})
    assert r.status_code == 200
    assert [x["tag"] for x in r.json()["releases"]] == ["v1.4.0", "v1.3.2"]
    assert admin.get("/api/v1/updates/notes", params={"key": "container:node-a/nope"}).status_code == 404


def test_breaking_hints():
    from ops_hub.releases import breaking

    body = """## What's new
- Faster start-up
- Fixed a crash when breaking out of a loop

## ⚠️ Breaking changes
- **The `DB_HOST` variable** is now `DATABASE_HOST`
* Port 8080 moved to 8081

## Fixes
- Small things
"""
    assert breaking(body) == [
        "Fixed a crash when breaking out of a loop",
        "The DB_HOST variable is now DATABASE_HOST",
        "Port 8080 moved to 8081",
    ]
    assert breaking("Manual migration required: run `app migrate` first.") == [
        "Manual migration required: run app migrate first."
    ]
    assert breaking("Bug fixes and speed-ups.") == []
    assert len(breaking("\n".join(f"- breaking {i}" for i in range(20)))) == 5
    assert breaking("- BREAKING: " + "x" * 400)[0].endswith("…")
