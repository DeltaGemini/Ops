# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import pytest

from ops_hub import cli
from ops_hub.config import ConfigError, Settings
from ops_hub.db import Database
from ops_hub.discovery import container_url, image_repository, service_for
from ops_hub.security import LoginThrottle, Sessions
from ops_hub.tlscert import ensure_certificate, fingerprint


@pytest.mark.parametrize(
    "image,repo",
    [
        ("jellyfin/jellyfin", "jellyfin/jellyfin"),
        ("lscr.io/linuxserver/sonarr:latest", "linuxserver/sonarr"),
        ("ghcr.io/immich-app/immich-server:v2.1.0", "immich-app/immich-server"),
        ("nginx@sha256:abc", "nginx"),
        ("localhost:5000/team/app:1", "team/app"),
        ("AdGuard/AdGuardHome", "adguard/adguardhome"),
    ],
)
def test_image_repository(image, repo):
    assert image_repository(image) == repo


@pytest.mark.parametrize(
    "image,service",
    [
        ("jellyfin/jellyfin:10.11", "jellyfin"),
        ("lscr.io/linuxserver/sonarr:latest", "sonarr"),
        ("ghcr.io/hotio/radarr", "radarr"),
        ("ghcr.io/immich-app/immich-server:release", "immich"),
        ("adguard/adguardhome", "adguardhome"),
        ("pihole/pihole:latest", "pihole"),
        ("nicolargo/glances:latest-full", "glances"),
        ("eclipse-mosquitto:2", "mosquitto"),
        ("ghcr.io/home-assistant/home-assistant:stable", "home-assistant"),
        ("some/unknown-thing", None),
    ],
)
def test_service_for(image, service):
    found = service_for(image)
    assert (found.id if found else None) == service


def test_service_label_override():
    assert service_for("my/custom-build", {"ops.widget": "sonarr"}).id == "sonarr"


def test_container_url():
    c = {"ports": [{"private": 8096, "public": 8096, "type": "tcp"}]}
    assert container_url(c, "192.0.2.10") == "http://192.0.2.10:8096"
    assert container_url(c, None) is None
    https = {"ports": [{"private": 53, "public": 53, "type": "udp"}, {"private": 443, "public": 8443, "type": "tcp"}]}
    assert container_url(https, "192.0.2.10") == "https://192.0.2.10:8443"
    assert container_url({"ports": [{"private": 80}]}, "192.0.2.10") is None  # not published
    assert container_url({"labels": {"ops.url": "https://media.example.internal"}}, None) == "https://media.example.internal"
    assert container_url(c, "2001:db8::1") == "http://[2001:db8::1]:8096"


def test_container_url_shared_and_host_networks():
    addr = "192.0.2.10"
    qbit = service_for("lscr.io/linuxserver/qbittorrent:latest")
    vpn = {"id": "a1b2c3d4e5f6" + "0" * 52, "name": "vpn", "ports": [
        {"ip": "0.0.0.0", "private": 8000, "public": 8000, "type": "tcp"},
        {"ip": "0.0.0.0", "private": 8080, "public": 8081, "type": "tcp"},
    ]}
    # Behind a VPN container: it has no ports, so use the VPN container's.
    behind = {"name": "qbittorrent", "ports": [], "config": {"network_mode": "container:" + vpn["id"]}}
    assert container_url(behind, addr, qbit, [vpn, behind]) == "http://192.0.2.10:8081"
    assert container_url(behind, addr, qbit, [behind]) is None  # peer not found
    # Host networking publishes nothing: use the service's usual web port.
    host = {"name": "qbittorrent", "ports": [], "config": {"network_mode": "host"}}
    assert container_url(host, addr, qbit) == "http://192.0.2.10:8080"
    assert container_url(host, addr, None) is None


def test_container_url_picks_the_web_ui():
    addr = "192.0.2.10"
    # Published only on loopback: unreachable from the hub, so no address.
    local = {"ports": [{"ip": "127.0.0.1", "private": 2375, "public": 2375, "type": "tcp"}]}
    assert container_url(local, addr) is None
    # Plain HTTP on 80 beats a TLS port that may not be set up.
    dns = {"ports": [
        {"ip": "0.0.0.0", "private": 53, "public": 53, "type": "tcp"},
        {"ip": "0.0.0.0", "private": 443, "public": 443, "type": "tcp"},
        {"ip": "0.0.0.0", "private": 80, "public": 3080, "type": "tcp"},
    ]}
    assert container_url(dns, addr) == "http://192.0.2.10:3080"
    # A known service's web port wins over the guesses.
    hub = {"ports": [
        {"ip": "0.0.0.0", "private": 8443, "public": 8443, "type": "tcp"},
        {"ip": "0.0.0.0", "private": 8080, "public": 8080, "type": "tcp"},
    ]}
    assert container_url(hub, addr) == "https://192.0.2.10:8443"
    assert container_url(hub, addr, service_for("ghcr.io/example/ops-hub:1.0")) == "http://192.0.2.10:8080"
    # Services without a web UI get no address, so no check.
    proxy = {"ports": [{"ip": "0.0.0.0", "private": 2375, "public": 2375, "type": "tcp"}]}
    assert container_url(proxy, addr, service_for("tecnativa/docker-socket-proxy:v0.5.0")) is None


def test_sessions():
    s = Sessions(b"k" * 32, lifetime=60)
    token = s.issue(now=1000)
    assert s.valid(token, now=1030)
    assert not s.valid(token, now=1061)
    assert not Sessions(b"x" * 32).valid(token, now=1030)
    assert not s.valid(token + "x", now=1030)
    assert not s.valid(None) and not s.valid("garbage")


def test_session_renewal():
    day = 86400
    s = Sessions(b"k" * 32, lifetime=90 * day)
    token = s.issue(now=0)
    assert s.renewal(token, now=day // 2) is None  # less than a day old
    fresh, remember = s.renewal(token, now=2 * day)
    assert remember and s.valid(fresh, now=91 * day) and not s.valid(token, now=91 * day)
    short = s.issue(now=0, remember=False)
    assert s.renewal(short, now=2 * day)[1] is False
    assert s.renewal(token, now=91 * day) is None  # expired: no renewal
    assert s.renewal("garbage") is None


def test_sessions_can_be_ended(tmp_path):
    password = {"value": "first"}
    store = tmp_path / "sessions.json"
    s = Sessions(b"k" * 32, store=store, password=lambda: password["value"])
    a, b = s.issue(now=0), s.issue(now=0)
    assert s.valid(a, now=1) and s.valid(b, now=1)
    assert s.end(a, now=1) and not s.valid(a, now=1) and s.valid(b, now=1)
    assert not s.end(a, now=2)  # already ended
    # Remembered across restarts.
    again = Sessions(b"k" * 32, store=store, password=lambda: password["value"])
    assert not again.valid(a, now=2) and again.valid(b, now=2)
    # Sign out everywhere.
    again.end_all()
    assert not again.valid(b, now=2)
    c = again.issue(now=3)
    assert Sessions(b"k" * 32, store=store, password=lambda: password["value"]).valid(c, now=4)
    # A new admin password ends every session.
    password["value"] = "second"
    assert not again.valid(c, now=4) and again.valid(again.issue(now=5), now=6)


def test_renewal_gives_old_token_a_minute(tmp_path):
    day = 86400
    s = Sessions(b"k" * 32, store=tmp_path / "s.json")
    token = s.issue(now=0)
    fresh, _ = s.renewal(token, now=2 * day)
    assert s.valid(token, now=2 * day + 30) and not s.valid(token, now=2 * day + 61)
    assert s.valid(fresh, now=2 * day + 61)


def test_a_damaged_session_file_ends_every_session(tmp_path):
    store = tmp_path / "s.json"
    s = Sessions(b"k" * 32, store=store)
    token = s.issue()
    store.write_text("{not json")
    assert not Sessions(b"k" * 32, store=store).valid(token)


def test_throttle():
    t = LoginThrottle(max_failures=2, lockout=10)
    t.failed("a", now=0)
    assert t.locked("a", now=0) == 0
    t.failed("a", now=0)
    assert t.locked("a", now=5) == 5
    assert t.locked("a", now=11) == 0
    t.succeeded("a")
    assert t.locked("a", now=0) == 0


def test_settings_from_env():
    standby = {
        "OPS_HUB_ROLE": "standby",
        "OPS_HUB_LISTEN": ":9000",
        "OPS_DATA_DIR": "/tmp/x",
        "OPS_PRIMARY_URL": "https://192.0.2.10:8443/",
        "OPS_PRIMARY_FINGERPRINT": "sha256:" + "ab" * 32,
        "OPS_PEER_KEY_FILE": "/run/secrets/peer_key",
    }
    s = Settings.from_env(standby)
    assert s.role == "standby" and not s.writable and s.web_listen == ("0.0.0.0", 9000)
    assert s.primary_url == "https://192.0.2.10:8443" and s.peer_interval == 60
    for missing in ("OPS_PRIMARY_URL", "OPS_PRIMARY_FINGERPRINT", "OPS_PEER_KEY_FILE"):
        with pytest.raises(ConfigError, match=missing):
            Settings.from_env({k: v for k, v in standby.items() if k != missing})
    with pytest.raises(ConfigError):
        Settings.from_env({**standby, "OPS_PRIMARY_URL": "http://192.0.2.10:8443"})
    with pytest.raises(ConfigError):
        Settings.from_env({**standby, "OPS_PRIMARY_FINGERPRINT": "sha256:nope"})
    with pytest.raises(ConfigError):
        Settings.from_env({**standby, "OPS_PEER_INTERVAL": "5"})
    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_HUB_ROLE": "boss"})
    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_HUB_LISTEN": "nope"})


def test_certificate_is_stable(tmp_path):
    cert, key = ensure_certificate(tmp_path)
    fp = fingerprint(cert)
    assert fp.startswith("sha256:") and len(fp) == 7 + 64
    assert (key.stat().st_mode & 0o777) == 0o600
    ensure_certificate(tmp_path)
    assert fingerprint(cert) == fp


def test_node_keys_stored_hashed(tmp_path):
    db = Database(tmp_path / "ops.db")
    db.add_node("node-a", "opsn_secret")
    raw = (tmp_path / "ops.db").read_bytes()
    assert b"opsn_secret" not in raw
    assert db.node_for_key("opsn_secret") == "node-a"
    assert db.node_for_key("opsn_other") is None


def test_cli_add_rotate_remove(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPS_DATA_DIR", str(tmp_path))
    assert cli.main(["add-node", "node-a", "--address", "192.0.2.10"]) == 0
    out = capsys.readouterr().out
    key = next(line.split()[-1] for line in out.splitlines() if line.startswith("Agent key:"))
    assert key.startswith("opsn_")
    assert "sha256:" in out
    assert cli.main(["add-node", "node-a"]) == 1
    assert cli.main(["add-node", "bad name!"]) == 2
    assert cli.main(["rotate-key", "node-a"]) == 0
    db = Database(tmp_path / "ops.db")
    assert db.node_for_key(key) is None  # old key no longer works
    assert cli.main(["list-nodes"]) == 0
    assert cli.main(["remove-node", "node-a"]) == 0
    assert cli.main(["remove-node", "node-a"]) == 1
