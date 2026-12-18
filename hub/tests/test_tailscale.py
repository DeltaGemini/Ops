# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tailscale device checks and their findings."""

from __future__ import annotations

import dataclasses
import json
import urllib.parse
from datetime import UTC

import pytest

from ops_hub import audit, tailscale

NOW = 1_800_000_000.0
DAY = 86400


def _iso(t: float) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeAPI:
    def __init__(self, devices, token_status=200, devices_status=200):
        self.devices, self.token_status, self.devices_status = devices, token_status, devices_status
        self.calls = []

    def __call__(self, url, method="GET", data=None, headers=None):
        self.calls.append((url, method, data, headers or {}))
        if url.endswith("/api/v2/oauth/token"):
            return self.token_status, json.dumps({"access_token": "tok-test", "expires_in": 3600}).encode()
        return self.devices_status, json.dumps({"devices": self.devices}).encode()


DEVICES = [
    {"name": "node-a.example.internal", "hostname": "node-a", "os": "linux", "clientVersion": "1.80.0",
     "updateAvailable": True, "lastSeen": _iso(NOW - 60), "expires": _iso(NOW + 10 * DAY),
     "keyExpiryDisabled": False, "authorized": True},
    {"name": "node-b.example.internal", "hostname": "node-b", "os": "linux", "clientVersion": "1.82.0",
     "lastSeen": _iso(NOW - 40 * DAY), "expires": "0001-01-01T00:00:00Z", "keyExpiryDisabled": True,
     "authorized": False},
    {"name": "node-c.example.internal", "hostname": "node-c", "os": "windows", "expires": _iso(NOW - DAY),
     "lastSeen": _iso(NOW - 2 * DAY)},
    {"name": "shared.example.internal", "hostname": "shared", "isExternal": True, "expires": _iso(NOW - DAY)},
]


def test_fetch_uses_client_credentials_and_maps_devices():
    api = FakeAPI(DEVICES)
    devices = tailscale.fetch("client-id", "CHANGE_ME", "-", request=api)
    (token_url, method, form, _), (list_url, _, _, headers) = api.calls
    assert token_url == "https://api.tailscale.com/api/v2/oauth/token" and method == "POST"
    assert urllib.parse.parse_qs(form.decode())["grant_type"] == ["client_credentials"]
    assert list_url == "https://api.tailscale.com/api/v2/tailnet/-/devices?fields=all"
    assert headers["Authorization"] == "Bearer tok-test"
    a = devices[0]
    assert a["name"] == "node-a.example.internal" and a["update_available"] and a["expires"] == NOW + 10 * DAY
    b = devices[1]
    assert b["expires"] is None and b["key_expiry_disabled"] and not b["authorized"]


@pytest.mark.parametrize("token,listing,text", [
    (401, 200, "refused the OAuth client"),
    (500, 200, "token endpoint answered 500"),
    (200, 403, "devices read scope"),
])
def test_fetch_errors(token, listing, text):
    with pytest.raises(tailscale.TailscaleError, match=text):
        tailscale.fetch("id", "CHANGE_ME", request=FakeAPI(DEVICES, token, listing))


def test_findings(state):
    state.db.set_setting(tailscale.SETTING, {"checked_at": NOW, "ok": True, "error": None,
                                             "devices": tailscale.fetch("id", "CHANGE_ME", request=FakeAPI(DEVICES))})
    got = {(f["rule"], f["node"]): f for f in tailscale.findings(state.db, now=NOW)}
    assert got[("tailscale_key_expiry", "Tailscale: node-a")]["severity"] == "medium"
    assert got[("tailscale_update", "Tailscale: node-a")]["severity"] == "low"
    assert got[("tailscale_unauthorized", "Tailscale: node-b")]["severity"] == "medium"
    assert got[("tailscale_stale_device", "Tailscale: node-b")]["severity"] == "low"
    assert got[("tailscale_key_expired", "Tailscale: node-c")]["severity"] == "critical"
    assert not any(n == "Tailscale: shared" for _, n in got)  # external devices aren't yours to fix
    assert not any(r == "tailscale_key_expiry" and n == "Tailscale: node-b" for r, n in got)
    urgent = {f["rule"]: f for f in tailscale.findings(state.db, now=NOW + 8 * DAY)}
    assert urgent["tailscale_key_expiry"]["severity"] == "high"


def test_check_stores_result_and_keeps_devices_on_failure(state, tmp_path):
    secret = tmp_path / "ts-secret"
    secret.write_text("CHANGE_ME\n")
    state.settings = dataclasses.replace(state.settings, tailscale_client_id="id", tailscale_secret_file=secret)
    check = tailscale.TailscaleCheck(state)
    assert check.configured and check.due(NOW)
    check.request = FakeAPI(DEVICES)
    entry = check.check(NOW)
    assert entry["ok"] and len(entry["devices"]) == 4
    assert not check.due(NOW + 3600)
    check.request = FakeAPI(DEVICES, token_status=401)
    entry = check.check(NOW + tailscale.EVERY)
    assert not entry["ok"] and "refused" in entry["error"] and len(entry["devices"]) == 4
    assert "CHANGE_ME" not in json.dumps(state.db.get_setting(tailscale.SETTING))
    status = tailscale.status(state)
    assert status["devices"] == 4 and status["ok"] is False
    state.tailscale = check
    assert any(f["rule"] == "tailscale_unauthorized" and f["node_online"] for f in audit.findings(state))


def test_standby_and_unconfigured_never_check(make_state):
    standby = make_state(role="standby")
    assert not tailscale.TailscaleCheck(standby).due(NOW)
    assert tailscale.status(standby) is None
