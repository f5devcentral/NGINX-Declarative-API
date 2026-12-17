"""Unit tests for pure-Python RFC 5280 X.509 PEM certificate inspector (`app/cert_inspector.py`)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

from app.builder import validate_reusable_profile
from app.cert_inspector import (
    build_synthetic_pem_certificate,
    build_synthetic_pem_private_key,
    get_tls_profile_expiry_status,
    inspect_pem_certificate,
    inspect_pem_private_key,
)
import pytest


def test_inspect_pem_certificate_extracts_cn_dn_sans_and_expiry_states() -> None:
    now = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)

    valid_pem = build_synthetic_pem_certificate(
        common_name="gateway.corp.example.com",
        organization="Example Corp",
        country="US",
        issuer_cn="Example Enterprise CA",
        not_before=now - timedelta(days=30),
        not_after=now + timedelta(days=180),
        dns_sans=["gateway.corp.example.com", "api.corp.example.com"],
    )
    info = inspect_pem_certificate(valid_pem, now=now)
    assert info["valid_x509"] is True
    assert info["common_name"] == "gateway.corp.example.com"
    assert "CN=gateway.corp.example.com" in info["subject_dn"]
    assert "O=Example Corp" in info["subject_dn"]
    assert "CN=Example Enterprise CA" in info["issuer_dn"]
    assert info["sans"] == ["DNS:gateway.corp.example.com", "DNS:api.corp.example.com"]
    assert info["expiry_status"] == "valid"
    assert info["days_remaining"] == 180

    # Base64-encoded PEM (as persisted in v5.7 declarations) is also supported transparently
    b64_pem = base64.b64encode(valid_pem.encode("utf-8")).decode("ascii")
    assert inspect_pem_certificate(b64_pem, now=now)["common_name"] == "gateway.corp.example.com"

    # Expiring within 15 days -> 'expiring_soon'
    soon_pem = build_synthetic_pem_certificate(
        common_name="soon.example.com",
        not_before=now - timedelta(days=60),
        not_after=now + timedelta(days=10),
    )
    soon_info = inspect_pem_certificate(soon_pem, now=now)
    assert soon_info["valid_x509"] is True
    assert soon_info["expiry_status"] == "expiring_soon"
    assert soon_info["days_remaining"] == 10

    # Already expired -> 'expired'
    expired_pem = build_synthetic_pem_certificate(
        common_name="expired.example.com",
        not_before=now - timedelta(days=400),
        not_after=now - timedelta(days=5),
    )
    exp_info = inspect_pem_certificate(expired_pem, now=now)
    assert exp_info["valid_x509"] is True
    assert exp_info["expiry_status"] == "expired"
    assert exp_info["days_remaining"] == -5


def test_tls_profile_expiry_status_ignores_keys_and_handles_invalid_pem() -> None:
    bad = inspect_pem_certificate("not-a-pem")
    assert bad["valid_x509"] is False
    assert bad["error"]

    key_rec = {
        "category": "certificates",
        "subtype": "key",
        "data": {"type": "key", "name": "k1", "contents": {"content": "bW9jay1rZXk="}},
    }
    assert get_tls_profile_expiry_status(key_rec) is None


def test_inspect_pem_private_key_and_builder_rejection_on_invalid_pems() -> None:
    valid_key_pem = build_synthetic_pem_private_key("prod-key")
    key_info = inspect_pem_private_key(valid_key_pem)
    assert key_info["valid_key"] is True
    assert key_info["format"] == "PKCS#8"
    assert key_info["key_algorithm"] == "EC (P-256)"

    # Base64-encoded PEM key also parses cleanly
    b64_key = base64.b64encode(valid_key_pem.encode("utf-8")).decode("ascii")
    assert inspect_pem_private_key(b64_key)["valid_key"] is True

    # Pasting a certificate into a key profile or a key into a certificate profile fails cleanly
    cert_pem = build_synthetic_pem_certificate(common_name="mismatch.example.com")
    cert_in_key = inspect_pem_private_key(cert_pem)
    assert cert_in_key["valid_key"] is False
    assert "CERTIFICATE" in cert_in_key["error"]

    key_in_cert = inspect_pem_certificate(valid_key_pem)
    assert key_in_cert["valid_x509"] is False
    assert "PRIVATE KEY" in key_in_cert["error"]

    # Truncated / corrupted / encrypted PEM blocks are rejected
    assert inspect_pem_private_key("-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----")["valid_key"] is False
    assert inspect_pem_private_key("-----BEGIN ENCRYPTED PRIVATE KEY-----\nMIIE\n-----END ENCRYPTED PRIVATE KEY-----")["valid_key"] is False
    assert inspect_pem_certificate("-----BEGIN CERTIFICATE-----\n!!!bad!!!\n-----END CERTIFICATE-----")["valid_x509"] is False

    # Builder rejects invalid inline PEM certificates and keys
    with pytest.raises(ValueError, match="Invalid TLS certificate PEM"):
        validate_reusable_profile(
            "certificates",
            "certificate",
            {"type": "certificate", "name": "bad_c", "contents": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"},
        )
    with pytest.raises(ValueError, match="Invalid TLS private key PEM"):
        validate_reusable_profile(
            "certificates",
            "key",
            {"type": "key", "name": "bad_k", "contents": "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----"},
        )
