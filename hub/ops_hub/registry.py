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
import threading
import time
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


MAX_REDIRECTS = 5
_REDIRECTS = (301, 302, 303, 307, 308)
_SSL = ssl.create_default_context()


def redirect_target(url: str, location: str, headers: dict[str, str],
                    private_ok: frozenset[str] = frozenset()) -> tuple[str, dict[str, str]]:
    """Where a redirect may go (registries send blobs and some manifests to a
    CDN): only to https and to hosts check_host() allows, and never with the
    registry token when the host changes. Returns (url, headers)."""
    newurl = urllib.parse.urljoin(url, location)
    target = urllib.parse.urlsplit(newurl)
    if target.scheme != "https":
        raise RegistryError(f"the registry redirected to a non-https address ({target.scheme or 'none'})")
    check_host(target.hostname, private_ok)
    if target.hostname != urllib.parse.urlsplit(url).hostname:
        headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
    return newurl, headers


class Pool:
    """Open connections kept for one check run, so the lookups for many
    images don't each start a new TLS session. Connections belong to the
    thread that opened them (http.client connections aren't thread-safe)."""

    def __init__(self) -> None:
        self._local = threading.local()
        self._lock = threading.Lock()
        self._all: list[http.client.HTTPSConnection] = []

    def get(self, host: str, port: int) -> tuple[http.client.HTTPSConnection, bool]:
        """(connection, whether it was used before)."""
        conns = self._conns()
        conn = conns.get((host, port))
        if conn is not None:
            return conn, True
        conn = _connect(host, port)
        conns[(host, port)] = conn
        with self._lock:
            self._all.append(conn)
        return conn, False

    def drop(self, host: str, port: int) -> None:
        conn = self._conns().pop((host, port), None)
        if conn is not None:
            conn.close()

    def close(self) -> None:
        with self._lock:
            conns, self._all = self._all, []
        for conn in conns:
            conn.close()

    def _conns(self) -> dict[tuple[str, int], http.client.HTTPSConnection]:
        conns = getattr(self._local, "conns", None)
        if conns is None:
            conns = self._local.conns = {}
        return conns


def _connect(host: str, port: int) -> http.client.HTTPSConnection:
    # Honour an https proxy from the environment, as urllib does.
    proxy = urllib.request.getproxies().get("https")
    if proxy and not urllib.request.proxy_bypass(host):
        p = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        conn = http.client.HTTPSConnection(p.hostname or "", p.port or 80, timeout=TIMEOUT, context=_SSL)
        conn.set_tunnel(host, port)
        return conn
    return http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=_SSL)


def _open(url: str, method: str, headers: dict[str, str], limit: int,
          private_ok: frozenset[str] = frozenset(), pool: Pool | None = None) -> _Response:
    """One request, following safe redirects. With a pool, connections
    stay open for the next request to the same host."""
    own = pool is None
    pool = pool or Pool()
    headers = {"User-Agent": f"ops-hub/{__version__}", **headers}
    try:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urllib.parse.urlsplit(url)
            if parts.scheme != "https":
                raise RegistryError(f"Ops only talks to registries over https, not {parts.scheme or 'no scheme'}")
            check_host(parts.hostname, private_ok)
            resp = _request(pool, parts, method, headers, limit)
            location = resp.headers.get("location")
            if resp.status in _REDIRECTS and location:
                url, headers = redirect_target(url, location, headers, private_ok)
                continue
            return resp
        raise RegistryError(f"{urllib.parse.urlsplit(url).hostname} redirected too many times")
    finally:
        if own:
            pool.close()


def _request(pool: Pool, parts: urllib.parse.SplitResult, method: str, headers: dict[str, str],
             limit: int) -> _Response:
    host, port = parts.hostname or "", parts.port or 443
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    for attempt in range(2):
        conn, reused = pool.get(host, port)
        try:
            conn.request(method, path, headers=headers)
            resp = conn.getresponse()
            body = resp.read(limit + 1)  # empty for HEAD; reading frees the connection
            if len(body) > limit:
                pool.drop(host, port)
                raise RegistryError("answer from the registry is too large")
            if resp.will_close or not resp.isclosed():
                pool.drop(host, port)
            # Error answers carry no body Ops uses.
            return _Response(resp.status, {k.lower(): v for k, v in resp.getheaders()},
                             body if resp.status < 400 else b"")
        except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as exc:
            # A kept connection the server closed meanwhile: once more, on a new one.
            pool.drop(host, port)
            if reused and attempt == 0:
                continue
            raise RegistryError(f"can't reach {host}: {exc}") from None
        except (http.client.HTTPException, OSError, ValueError) as exc:
            pool.drop(host, port)
            reason = getattr(exc, "reason", exc)
            raise RegistryError(f"can't reach {host}: {reason}") from None
    raise RegistryError(f"can't reach {host}")


def _challenge(header: str) -> dict[str, str]:
    """Parse 'Bearer realm="…",service="…",scope="…"'."""
    if not header.lower().startswith("bearer "):
        return {}
    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', header[7:])}


@dataclass
class Client:
    """One client per check run: it keeps anonymous tokens and open
    connections, and counts requests, so a run can report what it cost.
    Safe to share between the threads of one run."""

    tokens: dict[tuple[str, str], tuple[str, float]] = field(default_factory=dict)
    # Private-network registry hosts the owner allows (OPS_PRIVATE_REGISTRIES).
    private_ok: frozenset[str] = frozenset()
    requests: int = 0
    manifest_gets: int = 0
    # Each registry's login challenge, once seen: a token for the next
    # repository on that registry is fetched up front, saving the 401.
    challenges: dict[str, dict[str, str]] = field(default_factory=dict)
    pool: Pool = field(default_factory=Pool)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _count(self, manifest: bool = False) -> None:
        with self._lock:
            if manifest:
                self.manifest_gets += 1
            else:
                self.requests += 1

    def close(self) -> None:
        self.pool.close()

    def _open(self, url: str, method: str, headers: dict[str, str], limit: int) -> _Response:
        self._count()
        return _open(url, method, headers, limit, self.private_ok, pool=self.pool)

    def _token(self, host: str, repo: str, challenge: dict[str, str]) -> str:
        realm = challenge.get("realm")
        if not realm or urllib.parse.urlsplit(realm).scheme != "https":
            raise RegistryError(f"{host} asks for a login Ops doesn't support")
        query = {"scope": f"repository:{repo}:pull"}
        if challenge.get("service"):
            query["service"] = challenge["service"]
        resp = self._open(realm + "?" + urllib.parse.urlencode(query), "GET", {"Accept": "application/json"}, 64 * 1024)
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
        with self._lock:
            self.tokens[(host, repo)] = (token, time.monotonic() + max(30, lifetime) - 10)
            self.challenges[host] = challenge
        return token

    def _call(self, ref: ImageRef, method: str, path: str, accept: str, limit: int = MAX_MANIFEST) -> _Response:
        host = ref.api_host
        url = f"https://{host}/v2/{ref.repository}/{path}"
        headers = {"Accept": accept}
        with self._lock:
            cached = self.tokens.get((host, ref.repository))
            known = self.challenges.get(host)
        if cached and cached[1] > time.monotonic():
            headers["Authorization"] = f"Bearer {cached[0]}"
        elif known:
            headers["Authorization"] = f"Bearer {self._token(host, ref.repository, known)}"
        resp = self._open(url, method, headers, limit)
        if resp.status == 401:
            token = self._token(host, ref.repository, _challenge(resp.headers.get("www-authenticate", "")))
            headers["Authorization"] = f"Bearer {token}"
            resp = self._open(url, method, headers, limit)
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
        self._count(manifest=True)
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

    def labels(self, ref: ImageRef, config: str) -> dict[str, str]:
        """An image's labels, from its config (a small JSON document)."""
        resp = self._call(ref, "GET", f"blobs/{config}", "application/json")
        if "sha256:" + hashlib.sha256(resp.body).hexdigest() != config:
            raise RegistryError(f"{ref.registry} sent a different image config than asked for")
        try:
            labels = (json.loads(resp.body).get("config") or {}).get("Labels") or {}
        except (ValueError, AttributeError):
            raise RegistryError(f"{ref.registry} sent an unreadable image config") from None
        return {str(k): str(v) for k, v in labels.items()} if isinstance(labels, dict) else {}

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
