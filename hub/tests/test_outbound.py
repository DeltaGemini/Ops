# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the hub connects: registry hosts from image names, registry
redirects, ops.url labels and widget credentials."""

from __future__ import annotations

import time

import pytest

from ops_hub import registry
from ops_hub.config import ConfigError, Settings
from ops_hub.discovery import container_url, label_url
from ops_hub.registry import RegistryError, check_host


@pytest.fixture
def dns(monkeypatch):
    table = {"registry.example": ["203.0.113.5"], "lan-registry.example": ["192.168.0.10"],
             "sneaky.example": ["127.0.0.1"], "metadata.example": ["169.254.169.254"]}
    monkeypatch.setattr(registry, "_resolve", lambda host: table[host])
    return table


def test_check_host(dns):
    check_host("registry.example")
    for host in ("sneaky.example", "metadata.example", "127.0.0.1", "[::1]", "0.0.0.0"):
        with pytest.raises(RegistryError, match="never contacts"):
            check_host(host)
    with pytest.raises(RegistryError, match="OPS_PRIVATE_REGISTRIES"):
        check_host("lan-registry.example")
    check_host("lan-registry.example", frozenset({"lan-registry.example"}))
    # Allowing a private host never allows loopback.
    with pytest.raises(RegistryError):
        check_host("sneaky.example", frozenset({"sneaky.example"}))


def test_open_refuses_before_connecting(dns):
    with pytest.raises(RegistryError, match="https"):
        registry._open("http://registry.example/v2/", "GET", {}, 10)
    with pytest.raises(RegistryError, match="never contacts"):
        registry._open("https://sneaky.example/v2/", "GET", {}, 10)


def test_redirects_only_to_https_and_allowed_hosts(dns):
    url = "https://registry.example/v2/x"
    headers = {"Authorization": "Bearer t", "Accept": "x"}
    with pytest.raises(RegistryError, match="non-https"):
        registry.redirect_target(url, "http://registry.example/blob", headers)
    with pytest.raises(RegistryError, match="never contacts"):
        registry.redirect_target(url, "https://metadata.example/latest", headers)
    same, kept = registry.redirect_target(url, "/v2/other", headers)
    assert same == "https://registry.example/v2/other" and kept["Authorization"] == "Bearer t"
    # The token never goes to another host.
    dns["cdn.example"] = ["203.0.113.9"]
    other, dropped = registry.redirect_target(url, "https://cdn.example/blob", headers)
    assert other == "https://cdn.example/blob" and "Authorization" not in dropped and dropped["Accept"] == "x"


def test_private_registries_setting():
    s = Settings.from_env({"OPS_PRIVATE_REGISTRIES": "registry.example.internal:5000, 192.0.2.7"})
    assert s.private_registries == ("registry.example.internal", "192.0.2.7")
    with pytest.raises(ConfigError):
        Settings.from_env({"OPS_PRIVATE_REGISTRIES": "bad host/name"})


def test_ops_url_label_must_be_http():
    def c(url):
        return {"labels": {"ops.url": url}, "ports": []}

    assert label_url(c("https://app.example.internal/")) == "https://app.example.internal/"
    for bad in ("javascript:alert(1)", "data:text/html,x", "ftp://x", "//x", "http://", "x" * 600):
        assert label_url(c(bad)) is None
        assert container_url(c(bad), None) is None


def test_widget_credentials_stay_with_the_node(state):
    from ops_hub.widgets import _same_host

    assert _same_host("http://192.0.2.10:8096", "192.0.2.10")
    assert not _same_host("http://198.51.100.9:8096", "192.0.2.10")
    assert not _same_host("http://192.0.2.10", None)

    state.db.add_node("node-a", "key-a", "192.0.2.10")
    state.db.set_snapshot("node-a", {"collected_at": time.time(), "host": {"arch": "amd64"}, "containers": [
        {"id": "1", "name": "jellyfin", "image": "jellyfin/jellyfin:10.11", "state": "running", "status": "Up",
         "labels": {"ops.url": "http://198.51.100.9:8096"}, "ports": []}]})
    item = "container:node-a/jellyfin"
    state.db.set_widget_config(item, None, state.secrets.seal({"api_key": "CHANGE_ME"}), False)
    assert state.widgets.targets() == []
    assert "ops.url label points to another host" in state.widgets.cache[item]["error"]
    # Once the owner sets the address, the credentials go there.
    state.db.set_widget_config(item, "http://198.51.100.9:8096", state.secrets.seal({"api_key": "CHANGE_ME"}), False)
    [t] = state.widgets.targets()
    assert t.base == "http://198.51.100.9:8096" and t.creds
