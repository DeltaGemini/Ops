# SPDX-License-Identifier: AGPL-3.0-or-later
"""Self-signed certificates.

The agent endpoint's certificate: agents do not use a certificate
authority, they pin its SHA-256 fingerprint, shown when a node is added.
The dashboard can also use a self-signed certificate (OPS_WEB_TLS=
self-signed) when the owner has no certificate of their own.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CERT_NAME = "agent-tls.crt"
KEY_NAME = "agent-tls.key"
WEB_CERT_NAME = "web-tls.crt"
WEB_KEY_NAME = "web-tls.key"


def ensure_web_certificate(data_dir: Path, names: list[str]) -> tuple[Path, Path]:
    """The dashboard's self-signed certificate, valid for the given host
    names and addresses (browsers still warn once: nobody vouches for it)."""
    return ensure_certificate(data_dir, "ops-hub dashboard", WEB_CERT_NAME, WEB_KEY_NAME, names)


def ensure_certificate(
    data_dir: Path,
    common_name: str = "ops-hub",
    cert_name: str = CERT_NAME,
    key_name: str = KEY_NAME,
    names: list[str] | None = None,
) -> tuple[Path, Path]:
    cert_path, key_path = data_dir / cert_name, data_dir / key_name
    if cert_path.exists() and key_path.exists():
        return cert_path, key_path
    data_dir.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        # Long-lived on purpose: agents pin the fingerprint, not a CA chain.
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    if names:
        alt: list[x509.GeneralName] = []
        for n in names:
            try:
                alt.append(x509.IPAddress(ipaddress.ip_address(n)))
            except ValueError:
                alt.append(x509.DNSName(n))
        cert = cert.add_extension(x509.SubjectAlternativeName(alt), critical=False)
    cert = cert.sign(key, hashes.SHA256())
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def fingerprint(cert_path: Path) -> str:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return "sha256:" + digest


def not_after(cert_path: Path) -> float:
    """When the certificate expires, as a Unix time."""
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    return cert.not_valid_after_utc.timestamp()
