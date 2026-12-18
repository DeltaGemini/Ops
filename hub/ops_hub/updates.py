# SPDX-License-Identifier: AGPL-3.0-or-later
"""Update detection: which containers run an image that has a newer version.

Runs only on the hub in control (the primary, or the standby after a
takeover), every `OPS_UPDATE_INTERVAL` seconds (6 hours
by default) and when someone presses Check now. For each image and node
architecture in use it asks the image's registry, anonymously:

- what the image's tag points to now (a HEAD request; free on Docker Hub),
  and, only when that changed since the last check, the digests a node can
  know it by (index, platform manifest, config);
- for version tags (10.11, v1.2.3, 4.0.14-ls283), whether a higher version
  with the same shape exists.

Results are stored as the `image_updates` setting, so a standby gets them
with the setup copy and never contacts registries itself. Nothing is
pulled or changed here; after each check, containers whose update policy
allows it are updated automatically (see policies.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .registry import (
    Client,
    ImageRef,
    RegistryError,
    is_version,
    newer_versions,
    parse_ref,
)

log = logging.getLogger("ops.updates")

SETTING = "image_updates"
CACHE_META = "registry_cache"
STARTUP_DELAY = 60.0  # let agents report their containers first
MIN_MANUAL_GAP = 60.0
MAX_CACHE = 2000
# Images looked up at the same time: in all, and on any one registry (kept
# low so a check stays well inside registries' rate limits).
PARALLEL = 6
PER_REGISTRY = 2

SOURCE_LABELS = ("org.opencontainers.image.source", "org.opencontainers.image.url")


def image_key(ref: ImageRef, arch: str) -> str:
    return f"{ref.registry}/{ref.repository}:{ref.tag}|{arch}"


def node_arch(snapshot: dict[str, Any] | None) -> str:
    return ((snapshot or {}).get("host") or {}).get("arch") or "amd64"


def wanted_images(db: Any) -> dict[str, tuple[ImageRef, str]]:
    """Every image (and node architecture) used by a container on any node."""
    out: dict[str, tuple[ImageRef, str]] = {}
    for node in db.list_nodes():
        snap = node.snapshot or {}
        arch = node_arch(snap)
        for c in snap.get("containers") or []:
            if (c.get("labels") or {}).get("ops.updates", "").lower() == "off":
                continue
            ref = parse_ref(c.get("image", ""))
            if ref is not None:
                out.setdefault(image_key(ref, arch), (ref, arch))
    return out


def check_ref(client: Client, ref: ImageRef, arches: list[str], cache: dict[str, Any],
              tags: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    """Check one image for every node architecture that uses it: one HEAD
    request for the tag, then what each architecture's nodes can know it
    by. Returns {image_key: entry}."""
    base: dict[str, Any] = {
        "image": ref.name,
        "registry": ref.registry,
        "repository": ref.repository,
        "tag": ref.tag,
        "checked_at": time.time(),
        "ids": None,
        "newer": [],
        "major": [],
        "error": None,
    }
    out = {image_key(ref, arch): {**base, "arch": arch} for arch in arches}
    try:
        top = client.head_digest(ref)
        newer: tuple[list[str], list[str]] = ([], [])
        repo = f"{ref.registry}/{ref.repository}"
        if is_version(ref.tag):
            # Two tags of one repository checked at the same time may both
            # fetch its tag list; harmless, and rare.
            if repo not in tags:
                tags[repo] = client.tags(ref)
            newer = newer_versions(ref.tag, tags[repo])
    except RegistryError as exc:
        for entry in out.values():
            entry["error"] = str(exc)
        return out
    for arch in arches:
        entry = out[image_key(ref, arch)]
        try:
            # "|2": entries from before other variants were looked up are
            # resolved once more.
            ckey = f"{ref.registry}/{ref.repository}@{top}|{arch}|2"
            ids = cache.get(ckey)
            if ids is None:
                ids = client.resolve(ref, top, arch)
                cache[ckey] = ids
            ids = dict(ids)
            entry["variants"] = ids.pop("variants", [])
            entry["ids"] = ids
            # What the tag points to now (for a multi-platform image, its
            # index): the digest to pin to, for containers pinned by digest.
            entry["digest"] = top
            entry["newer"], entry["major"] = list(newer[0]), list(newer[1])
        except RegistryError as exc:
            entry["error"] = str(exc)
    return out


def check_image(client: Client, ref: ImageRef, arch: str, cache: dict[str, Any], tags: dict[str, list[str]]) -> dict[str, Any]:
    return check_ref(client, ref, [arch], cache, tags)[image_key(ref, arch)]


def container_update(container: dict[str, Any], arch: str, results: dict[str, Any]) -> dict[str, Any] | None:
    """How a container's image compares with its registry, or None when it
    isn't checked (built from an image ID, or `ops.updates=off`)."""
    labels = container.get("labels") or {}
    if labels.get("ops.updates", "").lower() == "off":
        return None
    image = container.get("image", "")
    source = next((labels[k] for k in SOURCE_LABELS if str(labels.get(k, "")).startswith("https://")), None)
    ref = parse_ref(image)
    if ref is None:
        if image.startswith("sha256:"):
            # Docker shows the ID when the tag was moved to another image after
            # the container was created: usually a newer image was pulled but
            # the container not recreated.
            return {"status": "untagged", "newer": [], "major": [], "source": source, "checked_at": None, "error": None}
        return None
    entry = (results.get("images") or {}).get(image_key(ref, arch))
    base = {"image": ref.name, "tag": ref.tag, "source": source}
    if not entry:
        return {**base, "status": "unchecked", "newer": [], "major": [], "checked_at": None, "error": None}
    if entry.get("error") or not entry.get("ids"):
        return {**base, "status": "unknown", "newer": [], "major": [], "checked_at": entry.get("checked_at"), "error": entry.get("error")}
    ids = {v for v in entry["ids"].values() if v} | set(entry.get("variants") or [])
    local = container.get("image_id") or ref.digest or ""
    status = "current" if local in ids else "update"
    newer = entry.get("newer") or []
    major = entry.get("major") or []
    if status == "current" and newer:
        status = "newer"
    elif status == "current" and major:
        # Shown, but not counted as waiting: a major upgrade is a decision.
        status = "major"
    out = {
        **base,
        "status": status,
        "newer": newer,
        "major": major,
        "checked_at": entry.get("checked_at"),
        "error": None,
    }
    if ref.digest and status == "update" and entry.get("digest"):
        # Pinned by digest: updating means changing the digest in the deploy
        # backend, so say which one the tag points to now.
        out["pin"] = image.split("@", 1)[0] + "@" + entry["digest"]
    return out


# Image IDs learnt from pulls, kept per image beyond what the registry said.
MAX_PULLED = 8


def record_pulled(db: Any, image: str, arch: str, image_id: str) -> bool:
    """Remember that pulling `image` on a node of `arch` gave `image_id`.

    The executor just pulled the tag, so that ID is what the tag points to
    now, even when the last update check is older than the image (a release
    published after the check). Without this the container would still
    look out of date until the next check, and updating it again would
    change nothing. Returns whether the results changed."""
    ref = parse_ref(image)
    if ref is None or ref.digest or not image_id.startswith("sha256:"):
        return False
    from .db import serialized

    @serialized
    def update(db: Any) -> bool:
        results = db.get_setting(SETTING) or {}
        entry = (results.get("images") or {}).get(image_key(ref, arch))
        if not entry or entry.get("error") or not entry.get("ids"):
            return False
        known = {v for v in entry["ids"].values() if v} | set(entry.get("variants") or [])
        if image_id in known:
            return False
        entry["pulled"] = ([image_id] + [v for v in entry.get("pulled") or [] if v != image_id])[:MAX_PULLED]
        entry["variants"] = list(entry.get("variants") or []) + [image_id]
        db.set_setting(SETTING, results)
        return True

    return update(db)


# What counts as waiting: things Ops can update. A newer tag ("newer") or a
# new major version needs a change in the deploy backend, so it is listed
# separately and not counted.
WAITING = ("update", "untagged")


@dataclass
class UpdateChecker:
    state: Any
    running: bool = False
    last_manual: float = 0.0
    started_at: float | None = None
    # (images checked, images to check) while a check runs.
    progress: tuple[int, int] | None = None
    _wake: asyncio.Event | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def wake(self) -> asyncio.Event:
        if self._wake is None:
            self._wake = asyncio.Event()
        return self._wake

    def results(self) -> dict[str, Any]:
        return self.state.db.get_setting(SETTING) or {}

    def status(self) -> dict[str, Any]:
        r = self.results()
        interval = self.state.settings.update_interval
        last = r.get("checked_at")
        return {
            "checked_at": last,
            "running": self.running,
            "interval": interval,
            "next_at": (last + interval) if (last and interval) else None,
            "duration": r.get("duration"),
            "requests": r.get("requests"),
            "errors": sum(1 for e in (r.get("images") or {}).values() if e.get("error")),
            "progress": ({"done": self.progress[0], "total": self.progress[1]}
                         if self.running and self.progress else None),
        }

    def request_check(self, now: float | None = None) -> str:
        """Check now. Returns 'started', 'running' or 'too_soon'."""
        now = time.time() if now is None else now
        if self.running:
            return "running"
        if now - self.last_manual < MIN_MANUAL_GAP:
            return "too_soon"
        self.last_manual = now
        self.wake.set()
        return "started"

    def check_once(self) -> dict[str, Any]:
        db = self.state.db
        started = time.time()
        try:
            cache = json.loads(db.get_meta(CACHE_META) or "{}")
        except ValueError:
            cache = {}
        client = Client(private_ok=frozenset(self.state.settings.private_registries))
        try:
            images = self._check_all(client, wanted_images(db), cache)
        finally:
            client.close()
        if len(cache) > MAX_CACHE:
            cache = dict(list(cache.items())[-MAX_CACHE:])
        db.set_meta(CACHE_META, json.dumps(cache, separators=(",", ":")))
        result = {
            "checked_at": time.time(),
            "duration": round(time.time() - started, 1),
            "requests": client.requests,
            "manifest_gets": client.manifest_gets,
            "images": images,
        }
        db.set_setting(SETTING, result)
        errors = sum(1 for e in images.values() if e["error"])
        log.info(
            "checked %d images in %.1f s (%d registry requests, %d manifest downloads, %d errors)",
            len(images), result["duration"], client.requests, client.manifest_gets, errors,
        )
        return result

    def _check_all(self, client: Client, wanted: dict[str, tuple[ImageRef, str]],
                   cache: dict[str, Any]) -> dict[str, Any]:
        """Check every image, a few at a time: up to PER_REGISTRY lanes for
        each registry, PARALLEL at most in all."""
        arches: dict[ImageRef, list[str]] = {}
        for ref, arch in wanted.values():
            arches.setdefault(ref, []).append(arch)
        queues: dict[str, deque[ImageRef]] = {}
        for ref in arches:
            queues.setdefault(ref.registry, deque()).append(ref)
        tags: dict[str, list[str]] = {}
        found: dict[str, Any] = {}
        self.progress = (0, len(wanted))

        def lane(queue: deque[ImageRef]) -> None:
            while True:
                try:
                    ref = queue.popleft()
                except IndexError:
                    return
                entries = check_ref(client, ref, arches[ref], cache, tags)
                with self._lock:
                    found.update(entries)
                    self.progress = (len(found), len(wanted))

        lanes = [q for _ in range(PER_REGISTRY) for q in queues.values()]
        with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="ops-updates") as pool:
            for f in [pool.submit(lane, q) for q in lanes]:
                f.result()
        # Same order as the containers were found in.
        return {key: found[key] for key in wanted}

    async def check(self) -> None:
        self.running = True
        self.started_at = time.time()
        try:
            await asyncio.to_thread(self.check_once)
        except Exception:  # noqa: BLE001 - keep the schedule going
            log.exception("update check failed")
            return
        finally:
            self.running = False
            self.progress = None
        try:
            from .update_alerts import notify  # imports this module

            await notify(self.state)
        except Exception:  # noqa: BLE001 - keep the schedule going
            log.exception("update notifications failed")
        try:
            from .policies import run_automatic  # policies imports this module

            await run_automatic(self.state)
        except Exception:  # noqa: BLE001 - keep the schedule going
            log.exception("automatic updates failed")

    async def run(self) -> None:
        try:
            await asyncio.wait_for(self.wake.wait(), STARTUP_DELAY)
        except TimeoutError:
            pass
        while True:
            if not self.state.writable:
                # Only the hub in control checks; look again in a minute
                # (a takeover can make this hub the one).
                self.wake.clear()
                await asyncio.sleep(60.0)
                continue
            interval = self.state.settings.update_interval
            last = self.results().get("checked_at")
            due = bool(interval) and (last is None or time.time() - last >= interval)
            if due or self.wake.is_set():
                self.wake.clear()
                await self.check()
                continue
            timeout = None
            if interval and last:
                timeout = max(1.0, min(last + interval - time.time(), 3600.0))
            try:
                await asyncio.wait_for(self.wake.wait(), timeout)
            except TimeoutError:
                pass
