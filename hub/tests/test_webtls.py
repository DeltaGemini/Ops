# SPDX-License-Identifier: AGPL-3.0-or-later

import datetime as dt
import ssl
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ops_hub import webtls
from ops_hub.config import ConfigError, Settings


def _cert(tmp_path, days):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dash.example.internal")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=days)).sign(key, hashes.SHA256()))
    c, k = tmp_path / "c.pem", tmp_path / "k.pem"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return c, k


def test_config(tmp_path):
    assert Settings.from_env({}).web_tls == "off"
    s = Settings.from_env({"OPS_WEB_TLS": "Self-Signed", "OPS_WEB_TLS_NAMES": "hub-a.example.internal, 192.0.2.10"})
    assert s.web_tls == "self-signed" and s.web_tls_names == ("hub-a.example.internal", "192.0.2.10")
    c, k = _cert(tmp_path, 90)
    s = Settings.from_env({"OPS_WEB_TLS": "files", "OPS_WEB_TLS_CERT_FILE": str(c), "OPS_WEB_TLS_KEY_FILE": str(k)})
    assert webtls.certificate(s) == (c, k)
    for bad in ({"OPS_WEB_TLS": "yes"}, {"OPS_WEB_TLS": "files"},
                {"OPS_WEB_TLS": "files", "OPS_WEB_TLS_CERT_FILE": str(tmp_path / "x"), "OPS_WEB_TLS_KEY_FILE": str(k)},
                {"OPS_WEB_TLS_CERT_FILE": str(c)}, {"OPS_WEB_TLS_NAMES": "bad name"}):
        with pytest.raises(ConfigError):
            Settings.from_env(bad)


def test_self_signed_names_and_regeneration(tmp_path):
    s = Settings(data_dir=tmp_path, hub_name="hub-a", web_tls="self-signed", web_tls_names=("192.0.2.10",))
    cert, key = webtls.certificate(s)
    assert webtls._sans(cert) == {"localhost", "127.0.0.1", "hub-a", "192.0.2.10"}
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)  # a usable pair
    first = cert.read_bytes()
    assert webtls.certificate(s)[0].read_bytes() == first  # kept while the names match
    s2 = Settings(data_dir=tmp_path, hub_name="hub-a", web_tls="self-signed", web_tls_names=("hub-a.example.internal",))
    cert2, _ = webtls.certificate(s2)
    assert cert2.read_bytes() != first and "hub-a.example.internal" in webtls._sans(cert2)
    assert (tmp_path / "agent-tls.crt").exists() is False  # the agent certificate is separate


def test_findings(tmp_path):
    assert [f["rule"] for f in webtls.findings(Settings(data_dir=tmp_path))] == ["dashboard_plain_http"]
    assert webtls.findings(Settings(data_dir=tmp_path, web_tls="self-signed")) == []
    for days, rule, sev in ((90, None, None), (10, "dashboard_cert_expiry", "medium"),
                            (2, "dashboard_cert_expiry", "high"), (-1, "dashboard_cert_expired", "critical")):
        c, k = _cert(tmp_path, days)
        out = webtls.findings(Settings(data_dir=tmp_path, web_tls="files", web_tls_cert_file=c, web_tls_key_file=k),
                              now=time.time())
        assert [(f["rule"], f["severity"]) for f in out] == ([(rule, sev)] if rule else [])
    c.write_text("not a certificate")
    out = webtls.findings(Settings(data_dir=tmp_path, web_tls="files", web_tls_cert_file=c, web_tls_key_file=k))
    assert out[0]["rule"] == "dashboard_cert_unreadable"


def test_findings_in_audit_list(make_state):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps

    from .conftest import PASSWORD

    plain = make_state(web_tls="off")
    web = TestClient(create_apps(plain)[0])
    web.post("/api/v1/auth/login", json={"password": PASSWORD})
    items = web.get("/api/v1/security/findings").json()["items"]
    assert [f["rule"] for f in items] == ["dashboard_plain_http"] and items[0]["node"] == "This hub"


def test_session_cookie_secure_over_https(make_state):
    from fastapi.testclient import TestClient

    from ops_hub.app import create_apps

    from .conftest import PASSWORD

    app = create_apps(make_state())[0]
    r = TestClient(app, base_url="https://testserver").post("/api/v1/auth/login", json={"password": PASSWORD})
    assert "secure" in r.headers["set-cookie"].lower()
    r = TestClient(app).post("/api/v1/auth/login", json={"password": PASSWORD})
    assert "secure" not in r.headers["set-cookie"].lower()
