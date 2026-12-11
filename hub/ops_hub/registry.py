# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small, anonymous client for container image registries.

Written from the OCI Distribution Specification and the Docker Registry
token authentication documentation. It only reads: manifest digests,
manifests and tag lists, for public images. No credentials are sent other
than the short-lived anonymous tokens the registries hand out.

Docker Hub counts manifest GETs against an anonymous pull allowance, but
not HEAD requests, so the checker asks for a digest with HEAD first and
only fetches manifests when that digest changed.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from . import __version__

TIMEOUT = 15.0
MAX_MANIFEST = 4 * 1024 * 1024
MAX_TAG_PAGES = 20
TAG_PAGE = 1000

DOCKER_HUB = "docker.io"
_HUB_API = "registry-1.docker.io"

INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
ACCEPT = ", ".join(INDEX_TYPES + MANIFEST_TYPES)

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_REPO = re.compile(r"^[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


class RegistryError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageRef:
    registry: str  # "docker.io", "ghcr.io", "lscr.io:443", ...
    repository: str  # "library/nginx", "linuxserver/sonarr"
    tag: str  # "latest" when none was given
    digest: str | None = None  # pinned digest, if the reference had one

    @property
    def name(self) -> str:
        """The usual short form: no docker.io, no library/."""
        repo = self.repository
        if self.registry == DOCKER_HUB:
            repo = repo.removeprefix("library/")
            return f"{repo}:{self.tag}"
        return f"{self.registry}/{repo}:{self.tag}"

    @property
    def api_host(self) -> str:
        return _HUB_API if self.registry == DOCKER_HUB else self.registry


def parse_ref(image: str) -> ImageRef | None:
    """'lscr.io/linuxserver/sonarr:4.0@sha256:…' → ImageRef. None for image
    IDs and anything that isn't a valid reference."""
    image = (image or "").strip()
    if not image or image.startswith("sha256:") or re.fullmatch(r"[0-9a-f]{12,64}", image):
        return None
    digest = None
    if "@" in image:
        image, digest = image.split("@", 1)
        if not _DIGEST.match(digest):
            return None
    parts = image.split("/")
    if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        registry, rest = parts[0].lower(), parts[1:]
    else:
        registry, rest = DOCKER_HUB, parts
    if registry in ("index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"):
        registry = DOCKER_HUB
    last = rest[-1]
    tag = "latest"
    if ":" in last:
        last, tag = last.rsplit(":", 1)
    rest[-1] = last
    repo = "/".join(rest)
    if registry == DOCKER_HUB and "/" not in repo:
        repo = f"library/{repo}"
    if not _REPO.match(repo) or not _TAG.match(tag):
        return None
    return ImageRef(registry, repo, tag, digest)


# --- versions -------------------------------------------------------------------

_VERSION = re.compile(r"^(v?)(\d+(?:\.\d+)*)((?:[-_+.][0-9A-Za-z.+_-]*)?)$")


def _shape(tag: str) -> tuple[str, int, str, tuple[int, ...]] | None:
    """For a version-like tag: (prefix, number of parts, suffix pattern,
    numbers). The suffix pattern has its digits replaced, so '-ls283' and
    '-ls290' share a shape while '-alpine' and '-rc1' don't."""
    m = _VERSION.match(tag)
    if not m:
        return None
    prefix, nums, suffix = m.groups()
    numbers = tuple(int(n) for n in nums.split("."))
    if len(numbers) == 1 and numbers[0] > 9999:
        return None  # dates and build numbers, not versions
    suffix_numbers = tuple(int(n) for n in re.findall(r"\d+", suffix))
    return prefix, len(numbers), re.sub(r"\d+", "#", suffix.lower()), numbers + suffix_numbers


def is_version(tag: str) -> bool:
    return _shape(tag) is not None


def newer_versions(current: str, tags: list[str], limit: int = 3) -> tuple[list[str], list[str]]:
    """Tags shaped like `current` (same prefix, number of parts and suffix)
    with a higher version, highest first, split in two: the same major
    version (first number), and higher major versions, which usually need
    upgrade steps (a database's data format, a breaking API). Both empty
    when `current` isn't a version (latest, stable, ...)."""
    mine = _shape(current)
    if mine is None:
        return [], []
    same: list[tuple[tuple[int, ...], str]] = []
    major: list[tuple[tuple[int, ...], str]] = []
    for t in tags:
        s = _shape(t)
        if s and s[:3] == mine[:3] and s[3] > mine[3]:
            (same if s[3][0] == mine[3][0] else major).append((s[3], t))
    same.sort(reverse=True)
    major.sort(reverse=True)
    return [t for _, t in same[:limit]], [t for _, t in major[:limit]]


def newer_tags(current: str, tags: list[str], limit: int = 3) -> list[str]:
    """Higher versions within the same major version, highest first."""
    return newer_versions(current, tags, limit)[0]


# --- HTTP -------------------------------------------------------------------------


@dataclass
class _Response:
    status: int
    headers: dict[str, str]
    body: bytes


# Home and office networks (and tailnets, which use 100.64.0.0/10). Python's
# is_private also covers documentation ranges, so the list is explicit.
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"))


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)]


def check_host(host: str | None, private_ok: frozenset[str] = frozenset()) -> None:
    """Refuse to contact a host that is, or resolves to, this machine, a
    link-local address (cloud metadata lives there) or another unusual
    address; and a private-network address unless the owner listed the
    host in OPS_PRIVATE_REGISTRIES. Registry hosts come from image names
    the nodes report, so without this a container's image name could make
    the hub probe its own network."""
    if not host:
        raise RegistryError("no registry host")
    name = host.lower().strip("[]")
    try:
        addresses = [name] if _is_ip(name) else _resolve(name)
    except (OSError, UnicodeError) as exc:
        raise RegistryError(f"can't resolve {host}: {exc}") from None
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%", 1)[0])
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise RegistryError(f"{host} points to {ip}, which Ops never contacts")
        if any(ip in net for net in PRIVATE_NETWORKS if net.version == ip.version) and name not in private_ok:
            raise RegistryError(f"{host} is on a private network ({ip}); list it in OPS_PRIVATE_REGISTRIES to check it")


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects (registries send blobs and some manifests to a CDN),
    only to https and to hosts check_host() allows, and never carry the
    registry token to another host."""

    private_ok: frozenset[str] = frozenset()

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https":
            raise RegistryError(f"the registry redirected to a non-https address ({target.scheme or 'none'})")
        check_host(target.hostname, self.private_ok)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and target.hostname != urllib.parse.urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


def _open(url: str, method: str, headers: dict[str, str], limit: int,
          private_ok: frozenset[str] = frozenset()) -> _Response:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise RegistryError(f"Ops only talks to registries over https, not {parts.scheme or 'no scheme'}")
    check_host(parts.hostname, private_ok)
    req = urllib.request.Request(url, method=method, headers={"User-Agent": f"ops-hub/{__version__}", **headers})
    ctx = ssl.create_default_context()
    redirect = _SafeRedirect()
    redirect.private_ok = private_ok
    opener = urllib.request.build_opener(redirect, urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            body = resp.read(limit + 1) if method != "HEAD" else b""
            if len(body) > limit:
                raise RegistryError("answer from the registry is too large")
            return _Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body)
    except urllib.error.HTTPError as exc:
        return _Response(exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, b"")
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RegistryError(f"can't reach {urllib.parse.urlsplit(url).hostname}: {reason}") from None


def _challenge(header: str) -> dict[str, str]:
    """Parse 'Bearer realm="…",service="…",scope="…"'."""
    if not header.lower().startswith("bearer "):
        return {}
    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', header[7:])}


@dataclass
class Client:
    """One client per check run: it keeps anonymous tokens and counts
    requests, so a run can report what it cost."""

    tokens: dict[tuple[str, str], tuple[str, float]] = field(default_factory=dict)
    # Private-network registry hosts the owner allows (OPS_PRIVATE_REGISTRIES).
    private_ok: frozenset[str] = frozenset()
    requests: int = 0
    manifest_gets: int = 0

    def _token(self, host: str, repo: str, challenge: dict[str, str]) -> str:
        realm = challenge.get("realm")
        if not realm or urllib.parse.urlsplit(realm).scheme != "https":
            raise RegistryError(f"{host} asks for a login Ops doesn't support")
        query = {"scope": f"repository:{repo}:pull"}
        if challenge.get("service"):
            query["service"] = challenge["service"]
        self.requests += 1
        resp = _open(realm + "?" + urllib.parse.urlencode(query), "GET", {"Accept": "application/json"}, 64 * 1024,
                     self.private_ok)
        if resp.status != 200:
            raise RegistryError(f"{host} refused an anonymous token ({resp.status}); private images aren't supported yet")
        try:
            data = json.loads(resp.body)
        except ValueError:
            raise RegistryError(f"{host} sent an unreadable token") from None
        token = data.get("token") or data.get("access_token")
        if not isinstance(token, str) or not token:
            raise RegistryError(f"{host} sent no token")
        lifetime = data.get("expires_in") if isinstance(data.get("expires_in"), int) else 60
        self.tokens[(host, repo)] = (token, time.monotonic() + max(30, lifetime) - 10)
        return token

    def _call(self, ref: ImageRef, method: str, path: str, accept: str, limit: int = MAX_MANIFEST) -> _Response:
        host = ref.api_host
        url = f"https://{host}/v2/{ref.repository}/{path}"
        headers = {"Accept": accept}
        cached = self.tokens.get((host, ref.repository))
        if cached and cached[1] > time.monotonic():
            headers["Authorization"] = f"Bearer {cached[0]}"
        self.requests += 1
        resp = _open(url, method, headers, limit, self.private_ok)
        if resp.status == 401:
            token = self._token(host, ref.repository, _challenge(resp.headers.get("www-authenticate", "")))
            headers["Authorization"] = f"Bearer {token}"
            self.requests += 1
            resp = _open(url, method, headers, limit, self.private_ok)
        if resp.status == 401 or resp.status == 403:
            raise RegistryError(
                f"{ref.name} wasn't found on {ref.registry}, or it's private (built locally?); "
                "private images aren't checked yet"
            )
        if resp.status == 404:
            raise RegistryError(f"{ref.name} wasn't found on {ref.registry} (built locally?)")
        if resp.status == 429:
            raise RegistryError(f"{ref.registry} rate limit reached; the next check tries again")
        if resp.status != 200:
            raise RegistryError(f"{ref.registry} answered {resp.status}")
        return resp

    def head_digest(self, ref: ImageRef) -> str:
        """The digest the tag points to now (an index or a manifest)."""
        resp = self._call(ref, "HEAD", f"manifests/{ref.tag}", ACCEPT)
        digest = resp.headers.get("docker-content-digest", "")
        if _DIGEST.match(digest):
            return digest
        # Some registries leave the header out of HEAD answers.
        return self.manifest(ref, ref.tag)[2]

    def manifest(self, ref: ImageRef, reference: str) -> tuple[str, dict[str, Any], str]:
        """(media type, manifest, digest) for a tag or digest."""
        self.manifest_gets += 1
        resp = self._call(ref, "GET", f"manifests/{reference}", ACCEPT)
        try:
            data = json.loads(resp.body)
        except ValueError:
            raise RegistryError(f"{ref.registry} sent an unreadable manifest") from None
        if not isinstance(data, dict):
            raise RegistryError(f"{ref.registry} sent an unexpected manifest")
        media = resp.headers.get("content-type", "").split(";")[0].strip() or str(data.get("mediaType") or "")
        digest = resp.headers.get("docker-content-digest", "")
        if not _DIGEST.match(digest):
            digest = "sha256:" + hashlib.sha256(resp.body).hexdigest()
        return media, data, digest

    def resolve(self, ref: ImageRef, top: str, arch: str) -> dict[str, str | None]:
        """For the index or manifest `top`: the digests a node of `arch` can
        know the image by (index, platform manifest, config)."""
        media, data, _ = self.manifest(ref, top)
        out: dict[str, str | None] = {"index": None, "manifest": top, "config": None}
        if media in INDEX_TYPES or "manifests" in data:
            entry = pick_platform(data.get("manifests") or [], arch)
            if entry is None:
                raise RegistryError(f"{ref.name} has no image for linux/{arch}")
            out["index"] = top
            out["manifest"] = entry["digest"]
            # Other images for the same architecture, such as amd64 v2 and v3
            # builds: Docker may pull one of those instead, on a CPU that
            # supports it, so a container running one is up to date too.
            others = [m["digest"] for m in same_arch(data.get("manifests") or [], arch) if m is not entry]
            media, data, _ = self.manifest(ref, entry["digest"])
            variants = []
            for digest in others[:MAX_VARIANTS]:
                _, vdata, _ = self.manifest(ref, digest)
                variants += [digest, _config(vdata)]
            if variants:
                out["variants"] = [v for v in variants if v]
        out["config"] = _config(data)
        return out

    def tags(self, ref: ImageRef) -> list[str]:
        """Every tag of the repository, following pagination (capped)."""
        found: list[str] = []
        path = f"tags/list?n={TAG_PAGE}"
        for _ in range(MAX_TAG_PAGES):
            resp = self._call(ref, "GET", path, "application/json", limit=8 * 1024 * 1024)
            try:
                data = json.loads(resp.body)
            except ValueError:
                raise RegistryError(f"{ref.registry} sent an unreadable tag list") from None
            found.extend(t for t in data.get("tags") or [] if isinstance(t, str))
            nxt = re.search(r"<([^>]+)>;\s*rel=\"?next\"?", resp.headers.get("link", ""))
            if not nxt:
                break
            target = urllib.parse.urlsplit(nxt.group(1))
            prefix = f"/v2/{ref.repository}/"
            if not target.path.startswith(prefix):
                break
            path = target.path[len(prefix) :] + (f"?{target.query}" if target.query else "")
        return found


MAX_VARIANTS = 4  # other images of one architecture worth fetching


def _config(manifest: dict[str, Any]) -> str | None:
    config = (manifest.get("config") or {}).get("digest")
    return config if isinstance(config, str) and _DIGEST.match(config) else None


def same_arch(manifests: list[dict[str, Any]], arch: str) -> list[dict[str, Any]]:
    """Every index entry for linux/`arch`, whatever its variant."""
    return [
        m for m in manifests
        if (m.get("platform") or {}).get("os") == "linux"
        and (m.get("platform") or {}).get("architecture") == arch
        and _DIGEST.match(str(m.get("digest", "")))
    ]


_ARCH_VARIANTS = {"arm64": {"v8", ""}, "arm": {"v7", ""}, "amd64": {""}}


def pick_platform(manifests: list[dict[str, Any]], arch: str) -> dict[str, Any] | None:
    """The index entry for linux/`arch`, skipping attestation entries."""
    wanted = _ARCH_VARIANTS.get(arch, {""})
    fallback = None
    for m in manifests:
        p = m.get("platform") or {}
        if p.get("os") != "linux" or p.get("architecture") != arch or not _DIGEST.match(str(m.get("digest", ""))):
            continue
        if (p.get("variant") or "") in wanted:
            return m
        fallback = fallback or m
    return fallback
