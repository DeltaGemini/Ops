# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release notes from GitHub, for the Updates page.

Fetched only when someone opens a container's release notes, anonymously
from GitHub's public REST API (one request per project), and cached for an
hour. The notes are returned as Markdown text; the web UI renders a safe
subset of it and never inserts HTML from GitHub into the page.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import registry

API = "https://api.github.com"
CACHE_SECONDS = 3600.0
MAX_CACHE = 200
MAX_BODY = 20_000
MAX_RELEASES = 15
FALLBACK_RELEASES = 5
PER_PAGE = 30

VERSION_LABEL = "org.opencontainers.image.version"
_GITHUB = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[/#?].*)?$")
_NUMBERS = re.compile(r"\d+(?:\.\d+)*")
# Words release notes use for changes that need the owner to act. A hint
# only: notes that don't say so can still break things.
_BREAKING = re.compile(
    r"breaking[ _-]?changes?|\bbreaking\b|action required|manual (?:action|steps?|intervention|migration)"
    r"|migration (?:is )?(?:required|needed)|backwards?[- ]incompatible|not backwards?[- ]compatible"
    r"|no longer supported|has been removed|were removed|is removed",
    re.IGNORECASE,
)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_MARKUP = re.compile(r"^[\s>*+\-\d.)]*|[*`]+")
MAX_BREAKING = 5
MAX_BREAKING_LINE = 200


class NotesError(Exception):
    pass


def github_repo(source: str | None) -> tuple[str, str] | None:
    m = _GITHUB.match(source or "")
    return (m.group(1), m.group(2)) if m else None


def _norm(tag: str) -> str:
    return tag.strip().lower().removeprefix("v")


def _numbers(tag: str) -> tuple[int, ...] | None:
    m = _NUMBERS.search(tag)
    return tuple(int(n) for n in m.group(0).split(".")) if m else None


def select(releases: list[dict[str, Any]], current: str | None) -> tuple[list[dict[str, Any]], bool]:
    """The releases newer than `current`, newest first, and whether the
    current version was recognised. Unrecognised: the latest few."""
    stable = [r for r in releases if not r.get("draft") and not r.get("prerelease")]
    if current:
        want = _norm(current)
        for i, r in enumerate(stable):
            if _norm(r.get("tag_name", "")) == want or _norm(r.get("name") or "") == want:
                return stable[:i][:MAX_RELEASES], True
        mine = _numbers(current)
        if mine:
            newer = [r for r in stable if (_numbers(r.get("tag_name", "")) or ()) > mine]
            if len(newer) < len(stable):  # the version scheme matched at least one older release
                return newer[:MAX_RELEASES], True
    return stable[:FALLBACK_RELEASES], False


def _plain(line: str) -> str:
    text = _MARKUP.sub("", _HEADING.sub(r"\1", line)).strip()
    return text if len(text) <= MAX_BREAKING_LINE else text[: MAX_BREAKING_LINE - 1] + "…"


def breaking(body: str) -> list[str]:
    """Lines of release notes that hint at a breaking change: lines that say
    so, and the items under a heading that does. At most MAX_BREAKING."""
    out: list[str] = []
    under = False
    for line in body.splitlines():
        heading = _HEADING.match(line)
        if heading:
            under = bool(_BREAKING.search(heading.group(1)))
            continue
        if not line.strip():
            continue
        if under or _BREAKING.search(line):
            text = _plain(line)
            if text and text not in out:
                out.append(text)
        if len(out) >= MAX_BREAKING:
            break
    return out


def _release(r: dict[str, Any]) -> dict[str, Any]:
    body = str(r.get("body") or "")
    return {
        "breaking": breaking(body),
        "tag": r.get("tag_name"),
        "name": r.get("name") or r.get("tag_name"),
        "published_at": r.get("published_at"),
        "url": r.get("html_url"),
        "body": body[:MAX_BODY],
        "truncated": len(body) > MAX_BODY,
    }


def current_version(container: dict[str, Any], update: dict[str, Any] | None) -> str | None:
    """The version the container runs: the image's version label, or its tag
    when that is a version (not when the tag has since moved)."""
    label = str((container.get("labels") or {}).get(VERSION_LABEL) or "").strip()
    if label:
        return label
    tag = (update or {}).get("tag")
    if tag and registry.is_version(tag) and (update or {}).get("status") != "update":
        return tag
    return None


@dataclass
class ReleaseNotes:
    cache: dict[str, tuple[float, list[dict[str, Any]]]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def releases(self, owner: str, repo: str, now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        key = f"{owner}/{repo}".lower()
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        data = self._fetch(owner, repo)
        with self.lock:
            self.cache[key] = (now, data)
            if len(self.cache) > MAX_CACHE:
                oldest = min(self.cache, key=lambda k: self.cache[k][0])
                self.cache.pop(oldest, None)
        return data

    def _fetch(self, owner: str, repo: str) -> list[dict[str, Any]]:
        url = f"{API}/repos/{owner}/{repo}/releases?per_page={PER_PAGE}"
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        try:
            resp = registry._open(url, "GET", headers, 4 * 1024 * 1024)
        except registry.RegistryError as exc:
            raise NotesError(str(exc).replace("can't reach", "Can't reach")) from None
        if resp.status in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0":
            reset = resp.headers.get("x-ratelimit-reset", "")
            when = time.strftime("%H:%M", time.localtime(int(reset))) if reset.isdigit() else "within the hour"
            raise NotesError(f"GitHub's hourly limit for anonymous requests is used up; try again after {when}.")
        if resp.status == 404:
            raise NotesError(f"{owner}/{repo} wasn't found on GitHub.")
        if resp.status != 200:
            raise NotesError(f"GitHub answered {resp.status}.")
        try:
            data = json.loads(resp.body)
        except ValueError:
            raise NotesError("GitHub sent an unexpected answer.") from None
        if not isinstance(data, list):
            raise NotesError("GitHub sent an unexpected answer.")
        return [r for r in data if isinstance(r, dict)]

    def for_container(self, container: dict[str, Any], update: dict[str, Any] | None) -> dict[str, Any]:
        source = (update or {}).get("source")
        found = github_repo(source)
        current = current_version(container, update)
        out: dict[str, Any] = {
            "source": source,
            "repo": None,
            "releases_url": None,
            "current": current,
            "current_known": False,
            "releases": [],
            "error": None,
        }
        if not found:
            out["error"] = "Release notes can only be shown for projects on GitHub." if source else (
                "The image doesn't say where its source code lives."
            )
            return out
        owner, repo = found
        out["repo"] = f"{owner}/{repo}"
        out["releases_url"] = f"https://github.com/{owner}/{repo}/releases"
        try:
            chosen, known = select(self.releases(owner, repo), current)
        except NotesError as exc:
            out["error"] = str(exc)
            return out
        out["current_known"] = known
        out["releases"] = [_release(r) for r in chosen]
        return out
