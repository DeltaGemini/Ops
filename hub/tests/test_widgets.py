# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service widgets against fake services."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ops_hub import widgets
from ops_hub.secretbox import SecretBox

API_KEY = "CHANGE_ME_0123456789abcdef"
NODE_KEY = "opsn_test-key"


class FakeServices(BaseHTTPRequestHandler):
    """Answers like Jellyfin, Immich, AdGuard Home, Sonarr and qBittorrent, enough for the widgets."""

    seen: list[tuple[str, dict]] = []
    qbit_logins: list[dict] = []
    qbit_logouts: list[str] = []
    qbit_status = 200  # 403: the address is banned

    def do_POST(self):  # noqa: N802
        import urllib.parse

        length = int(self.headers.get("Content-Length") or 0)
        form = dict(urllib.parse.parse_qsl(self.rfile.read(length).decode()))
        if self.path == "/qb/api/v2/auth/login":
            FakeServices.qbit_logins.append(form)
            if FakeServices.qbit_status != 200:
                return self._send(FakeServices.qbit_status)
            ok = form == {"username": "admin", "password": "CHANGE_ME"}
            self.send_response(200)
            if ok:
                self.send_header("Set-Cookie", "SID=s3ss10n; HttpOnly; SameSite=Strict; path=/")
            self.end_headers()
            self.wfile.write(b"Ok." if ok else b"Fails.")
            return
        if self.path == "/qb5/api/v2/auth/login":
            ok = form == {"username": "admin", "password": "CHANGE_ME"}
            self.send_response(200 if ok else 401)
            if ok:
                self.send_header("Set-Cookie", "SID=s3ss10n; HttpOnly; SameSite=Strict; path=/")
            self.end_headers()
            return
        if self.path in ("/qb/api/v2/auth/logout", "/qb5/api/v2/auth/logout"):
            FakeServices.qbit_logouts.append(self.headers.get("Cookie", ""))
            return self._send(200)
        self._send(404)

    def _send(self, status: int, body: object = None) -> None:
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        FakeServices.seen.append((self.path, dict(self.headers)))
        h = self.headers
        p = self.path
        jf_ok = h.get("Authorization") == f'MediaBrowser Token="{API_KEY}"'
        routes = {
            "/jf/System/Info/Public": (200, {"ServerName": "media", "Version": "10.11.0"}),
            "/jf/Items/Counts": (200, {"MovieCount": 120, "SeriesCount": 30, "EpisodeCount": 900}) if jf_ok else (401, None),
            "/jf/Sessions?activeWithinSeconds=600": (200, [{"NowPlayingItem": {"Id": "x"}}, {}]) if jf_ok else (401, None),
            "/im/api/server/ping": (200, {"res": "pong"}),
            "/im/api/server/version": (200, {"major": 2, "minor": 3, "patch": 1}),
            "/im/api/server/statistics": (403, None),
            "/im/api/assets/statistics": (200, {"images": 5000, "videos": 200, "total": 5200})
            if h.get("x-api-key") == API_KEY
            else (401, None),
            "/sonarr/ping": (200, {"status": "OK"}),
        }
        if p.startswith("/adguard/control/"):
            import base64

            good = "Basic " + base64.b64encode(b"admin:CHANGE_ME").decode()
            if h.get("Authorization") != good:
                return self._send(401)
            if p.endswith("/status"):
                return self._send(200, {"version": "v0.107.60", "protection_enabled": True})
            return self._send(200, {"num_dns_queries": 1000, "num_blocked_filtering": 250, "avg_processing_time": 0.0042})
        if p.startswith("/sonarr/api/v3/"):
            if h.get("X-Api-Key") != API_KEY:
                return self._send(401)
            sub = p.removeprefix("/sonarr/api/v3/")
            return self._send(
                200,
                {
                    "system/status": {"version": "4.0.15"},
                    "queue?pageSize=1": {"totalRecords": 3, "records": []},
                    "wanted/missing?pageSize=1": {"totalRecords": 17, "records": []},
                    "health": [{"type": "warning"}],
                }.get(sub, {}),
            )
        if p.startswith(("/qb/api/v2/", "/qb5/api/v2/")):
            modern = p.startswith("/qb5/")
            # Like qBittorrent 5.3: only "Authorization: Bearer" carries a key;
            # without a session (wrong key, or a key in any other header) 403.
            key_ok = modern and h.get("Authorization") == f"Bearer {API_KEY}"
            if not key_ok and h.get("Cookie") != "SID=s3ss10n":
                return self._send(403)
            sub = p.removeprefix("/qb5/api/v2/" if modern else "/qb/api/v2/")
            if sub == "app/version":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"v5.1.2")
                return
            return self._send(200, {
                "transfer/info": {"dl_info_speed": 2_500_000, "up_info_speed": 40_000, "connection_status": "firewalled"},
                "torrents/info?filter=downloading": [{"name": "a"}, {"name": "b"}],
                "torrents/info?filter=stalled_downloading": [{"name": "b"}],
                "torrents/info?filter=errored": [],
            }.get(sub))
        if p == "/broken/":
            return self._send(500)
        if p == "/garbage/System/Info/Public":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"not json")
            return
        status, body = routes.get(p, (404, None))
        self._send(status, body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def services():
    srv = HTTPServer(("127.0.0.1", 0), FakeServices)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def stats(result):
    return {s["label"]: s["value"] for s in result.stats}


def test_jellyfin(services):
    basic = widgets.run("jellyfin", services + "/jf", {})
    assert basic.status == "up" and basic.version == "10.11.0" and basic.stats == []
    full = widgets.run("jellyfin", services + "/jf", {"api_key": API_KEY})
    assert stats(full) == {"Streaming": 1, "Movies": 120, "Series": 30, "Episodes": 900}
    assert widgets.run("jellyfin", services + "/jf", {"api_key": "wrong"}).status == "auth"


def test_immich_falls_back_to_user_statistics(services):
    r = widgets.run("immich", services + "/im", {"api_key": API_KEY})
    assert r.status == "up" and r.version == "2.3.1"
    assert stats(r) == {"Photos": 5000, "Videos": 200}


def test_adguard(services):
    assert widgets.run("adguardhome", services + "/adguard", {}).status in ("up", "down")  # reachability only
    r = widgets.run("adguardhome", services + "/adguard", {"username": "admin", "password": "CHANGE_ME"})
    assert r.version == "v0.107.60"
    assert stats(r) == {"Queries": 1000, "Blocked": 250, "Blocked %": 25.0, "Latency": 4.2}
    assert widgets.run("adguardhome", services + "/adguard", {"username": "admin", "password": "x"}).status == "auth"


def test_qbittorrent(services):
    FakeServices.qbit_logins.clear()
    FakeServices.qbit_logouts.clear()
    base = services + "/qb"
    r = widgets.run("qbittorrent", base, {"username": "admin", "password": "CHANGE_ME"})
    assert r.status == "up" and r.version == "v5.1.2"
    assert stats(r) == {"Down": 2_500_000, "Up": 40_000, "Downloading": 2, "Stalled": 1, "Connection": "firewalled"}
    assert {s["label"]: s["kind"] for s in r.stats}["Down"] == "rate"
    assert FakeServices.qbit_logouts == ["SID=s3ss10n"]  # logs out again


def test_qbittorrent_wrong_password_is_not_retried(services, monkeypatch):
    monkeypatch.setattr(widgets, "_qbit_refused", {})
    FakeServices.qbit_logins.clear()
    ctx = widgets.Ctx(services + "/qb", {"username": "admin", "password": "wrong"})
    assert widgets.qbittorrent(ctx, now=1000.0).status == "auth"
    assert widgets.qbittorrent(ctx, now=1000.0 + 600).status == "auth"
    assert len(FakeServices.qbit_logins) == 1  # no second try within the hour: qBittorrent bans repeat failures
    widgets.qbittorrent(ctx, now=1000.0 + widgets.QBIT_RETRY_AFTER + 1)
    assert len(FakeServices.qbit_logins) == 2
    # New credentials are tried straight away.
    good = widgets.Ctx(services + "/qb", {"username": "admin", "password": "CHANGE_ME"})
    assert widgets.qbittorrent(good, now=1000.0 + 700).status == "up"


def test_qbittorrent_5_2_api_key_and_login(services, monkeypatch):
    monkeypatch.setattr(widgets, "_qbit_refused", {})
    FakeServices.qbit_logouts.clear()
    base = services + "/qb5"
    r = widgets.run("qbittorrent", base, {"api_key": API_KEY, "username": "old", "password": "stale"})
    assert r.status == "up" and r.version == "v5.1.2" and stats(r)["Downloading"] == 2  # the key wins
    assert FakeServices.qbit_logouts == []  # no session with a key
    assert widgets.run("qbittorrent", base, {"api_key": "wrong"}).status == "auth"
    # 5.2+ answers a good login with an empty 200 and a bad one with 401.
    assert widgets.run("qbittorrent", base, {"username": "admin", "password": "CHANGE_ME"}).status == "up"
    assert widgets.run("qbittorrent", base, {"username": "admin", "password": "nope"}).status == "auth"


def test_qbittorrent_banned(services, monkeypatch):
    monkeypatch.setattr(widgets, "_qbit_refused", {})
    monkeypatch.setattr(FakeServices, "qbit_status", 403)
    r = widgets.run("qbittorrent", services + "/qb", {"username": "admin", "password": "CHANGE_ME"})
    assert r.status == "auth" and "banned" in r.error


def test_qbittorrent_without_login_checks_reachability(services):
    assert widgets.run("qbittorrent", services + "/broken/", {}).status == "down"


def test_sonarr(services):
    assert widgets.run("sonarr", services + "/sonarr", {}).status == "up"  # /ping, no key needed
    r = widgets.run("sonarr", services + "/sonarr", {"api_key": API_KEY})
    assert r.version == "4.0.15"
    assert stats(r) == {"Queue": 3, "Missing": 17, "Health issues": 1}


def test_down_and_broken(services):
    assert widgets.run(None, "http://127.0.0.1:1", {}).status == "down"
    assert widgets.run(None, services + "/broken/", {}).status == "down"
    r = widgets.run("jellyfin", services + "/garbage", {})
    assert r.status == "up" and r.version is None  # not JSON: still reachable, no details


def test_secretbox_roundtrip(tmp_path):
    box = SecretBox(tmp_path / "k")
    token = box.seal({"api_key": API_KEY})
    assert API_KEY not in token and box.open(token) == {"api_key": API_KEY}
    assert (tmp_path / "k").stat().st_mode & 0o777 == 0o600
    assert SecretBox(tmp_path / "other").open(token) is None  # wrong key
    with pytest.raises(FileNotFoundError):
        SecretBox(tmp_path / "missing", create=False)


def _snapshot(port: int) -> dict:
    return {
        "type": "snapshot",
        "host": {"hostname": "node-a", "arch": "amd64"},
        "docker": {"available": True, "version": "29.0.0"},
        "containers": [
            {
                "id": "a1",
                "name": "jellyfin",
                "image": "jellyfin/jellyfin:10.11",
                "state": "running",
                "ports": [{"ip": "0.0.0.0", "private": 8096, "public": port, "type": "tcp"}],
            },
            {"id": "a2", "name": "stopped-sonarr", "image": "linuxserver/sonarr", "state": "exited", "ports": []},
        ],
    }


def test_widget_config_api(state, agent_client, admin, services, caplog):
    import urllib.parse

    port = urllib.parse.urlsplit(services).port
    state.db.add_node("node-a", NODE_KEY, "127.0.0.1")
    with agent_client.websocket_connect("/agent/v1/connect", headers={"Authorization": f"Bearer {NODE_KEY}"}) as ws:
        ws.receive_json()
        ws.send_json(_snapshot(port))
        ws.send_json({"type": "heartbeat"})

        types = admin.get("/api/v1/widgets/types").json()
        assert {t["id"] for t in types} >= {"jellyfin", "immich", "adguardhome", "sonarr", "radarr", "prowlarr"}

        item = "container:node-a/jellyfin"
        r = admin.put(
            "/api/v1/widgets/config", json={"item": item, "api_key": API_KEY, "url": services + "/jf"}
        )
        assert r.status_code == 200, r.text
        assert r.json()["configured"] and r.json()["widget"]["status"] == "up"
        assert API_KEY not in r.text

        dash = admin.get("/api/v1/dashboard")
        assert API_KEY not in dash.text
        c = next(c for c in dash.json()["nodes"][0]["containers"] if c["name"] == "jellyfin")
        assert c["widget"]["type"] == "jellyfin" and c["widget"]["configured"] is True
        assert {s["label"] for s in c["widget"]["stats"]} >= {"Movies", "Streaming"}
        assert API_KEY not in state.db._conn.execute("SELECT secret FROM widget_config").fetchone()[0]

        # Changing only the URL keeps the stored key.
        admin.put("/api/v1/widgets/config", json={"item": item, "url": services + "/jf"})
        assert admin.get("/api/v1/dashboard").json()["nodes"][0]["containers"][0]["widget"]["configured"]
        # An empty string clears it.
        r = admin.put("/api/v1/widgets/config", json={"item": item, "api_key": ""})
        assert r.json()["configured"] is False

        # Polling skips stopped containers.
        asyncio.run(state.widgets.poll_once())
        assert "container:node-a/stopped-sonarr" not in state.widgets.cache

        assert admin.delete("/api/v1/widgets/config", params={"item": item}).json() == {"ok": True}
        assert admin.put("/api/v1/widgets/config", json={"item": "node:node-a", "api_key": "x"}).status_code == 422
        assert admin.put(
            "/api/v1/widgets/config", json={"item": item, "url": "http://user:pw@example.internal"}
        ).status_code == 422
    assert API_KEY not in caplog.text


def test_widget_config_needs_primary(make_state):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps
    from tests.conftest import PASSWORD

    client = TestClient(create_apps(make_state(role="standby"))[0])
    client.post("/api/v1/auth/login", json={"password": PASSWORD})
    r = client.put("/api/v1/widgets/config", json={"item": "container:node-a/x", "api_key": "k"})
    assert r.status_code == 409
