"""Pure-Python RFC 5280 X.509 PEM certificate inspector and expiry classifier (zero external deps)."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

_PEM_CERT_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----\s*(.*?)\s*-----END CERTIFICATE-----",
    re.DOTALL,
)

_PEM_ANY_BLOCK_RE = re.compile(
    r"-----BEGIN ([A-Z0-9 ]+?)-----\s*(.*?)\s*-----END \1-----",
    re.DOTALL,
)

_OID_ATTRIBUTE_NAMES: dict[str, str] = {
    "2.5.4.3": "CN",
    "2.5.4.6": "C",
    "2.5.4.7": "L",
    "2.5.4.8": "ST",
    "2.5.4.10": "O",
    "2.5.4.11": "OU",
    "2.5.4.5": "serialNumber",
    "1.2.840.113549.1.9.1": "emailAddress",
    "0.9.2342.19200300.100.1.1": "UID",
    "0.9.2342.19200300.100.1.25": "DC",
}

_OID_SIG_ALGORITHMS: dict[str, str] = {
    "1.2.840.113549.1.1.11": "SHA256withRSA",
    "1.2.840.113549.1.1.12": "SHA384withRSA",
    "1.2.840.113549.1.1.13": "SHA512withRSA",
    "1.2.840.113549.1.1.5": "SHA1withRSA",
    "1.2.840.113549.1.1.10": "RSASSA-PSS",
    "1.2.840.10045.4.3.2": "ECDSAwithSHA256",
    "1.2.840.10045.4.3.3": "ECDSAwithSHA384",
    "1.2.840.10045.4.3.4": "ECDSAwithSHA512",
    "1.3.101.112": "Ed25519",
    "1.3.101.113": "Ed448",
}

_OID_PUBKEY_ALGORITHMS: dict[str, str] = {
    "1.2.840.113549.1.1.1": "RSA",
    "1.2.840.10045.2.1": "EC",
    "1.3.101.112": "Ed25519",
    "1.3.101.113": "Ed448",
}

_OID_EC_CURVES: dict[str, str] = {
    "1.2.840.10045.3.1.7": "P-256",
    "1.3.132.0.34": "P-384",
    "1.3.132.0.35": "P-521",
}


def _read_tlv(data: bytes, offset: int = 0) -> tuple[int, bytes, int]:
    """Read a single ASN.1 DER ``(tag, value_bytes, next_offset)`` tuple."""
    n = len(data)
    if offset >= n:
        raise ValueError("Unexpected end of ASN.1 DER data.")
    tag = data[offset]
    idx = offset + 1
    if (tag & 0x1F) == 0x1F:
        # High-tag-number form
        while idx < n and (data[idx] & 0x80):
            idx += 1
        idx += 1
    if idx >= n:
        raise ValueError("Truncated ASN.1 length.")
    first_len = data[idx]
    idx += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or idx + num_octets > n:
            raise ValueError("Invalid ASN.1 definite length.")
        length = int.from_bytes(data[idx : idx + num_octets], "big")
        idx += num_octets
    end = idx + length
    if end > n:
        raise ValueError("ASN.1 value exceeds outer container bounds.")
    return tag, data[idx:end], end


def _iter_children(seq_bytes: bytes) -> list[tuple[int, bytes]]:
    items: list[tuple[int, bytes]] = []
    pos = 0
    end = len(seq_bytes)
    while pos < end:
        tag, val, pos = _read_tlv(seq_bytes, pos)
        items.append((tag, val))
    return items


def _decode_oid(val: bytes) -> str:
    if not val:
        return ""
    first = val[0]
    arcs = [min(2, first // 40), first - 40 * min(2, first // 40)]
    acc = 0
    for b in val[1:]:
        acc = (acc << 7) | (b & 0x7F)
        if not (b & 0x80):
            arcs.append(acc)
            acc = 0
    return ".".join(str(a) for a in arcs)


def _decode_asn1_string(tag: int, val: bytes) -> str:
    if tag == 0x1E:  # BMPString (UTF-16BE)
        return val.decode("utf-16-be", errors="replace")
    if tag == 0x1C:  # UniversalString (UTF-32BE)
        return val.decode("utf-32-be", errors="replace")
    if tag == 0x0C:  # UTF8String
        return val.decode("utf-8", errors="replace")
    return val.decode("latin-1", errors="replace")


def _parse_x509_name(name_seq: bytes) -> tuple[str, dict[str, list[str]]]:
    """Parse an X.509 ``Name`` (SEQUENCE OF RDN SET) into ``(dn_string, attrs_by_short_name)``."""
    rdn_parts: list[str] = []
    attrs: dict[str, list[str]] = {}
    for set_tag, rdn_set in _iter_children(name_seq):
        if set_tag != 0x31:
            continue
        ava_parts: list[str] = []
        for seq_tag, ava_seq in _iter_children(rdn_set):
            if seq_tag != 0x30:
                continue
            ava_items = _iter_children(ava_seq)
            if len(ava_items) < 2 or ava_items[0][0] != 0x06:
                continue
            oid = _decode_oid(ava_items[0][1])
            attr_key = _OID_ATTRIBUTE_NAMES.get(oid, oid)
            v_tag, v_bytes = ava_items[1]
            attr_val = _decode_asn1_string(v_tag, v_bytes).strip()
            attrs.setdefault(attr_key, []).append(attr_val)
            ava_parts.append(f"{attr_key}={attr_val}")
        if ava_parts:
            rdn_parts.append("+".join(ava_parts))
    return ", ".join(rdn_parts), attrs


def _parse_asn1_time(tag: int, val: bytes) -> datetime:
    raw = val.decode("ascii", errors="strict").strip()
    if raw.endswith("Z"):
        core = raw[:-1]
        tz = timezone.utc
    elif "+" in raw or "-" in raw:
        m = re.match(r"^(\d+)([+-])(\d{2})(\d{2})$", raw)
        if not m:
            raise ValueError(f"Unsupported ASN.1 time format '{raw}'.")
        core, sign, hh, mm = m.groups()
        offset = timedelta(hours=int(hh), minutes=int(mm))
        tz = timezone(offset if sign == "+" else -offset)
    else:
        core = raw
        tz = timezone.utc

    core = core.split(".", 1)[0]
    if tag == 0x17:  # UTCTime: YYMMDDHHMM[SS]
        yy = int(core[0:2])
        year = (2000 + yy) if yy < 50 else (1900 + yy)
        month = int(core[2:4])
        day = int(core[4:6])
        hour = int(core[6:8])
        minute = int(core[8:10])
        sec = int(core[10:12]) if len(core) >= 12 else 0
    elif tag == 0x18:  # GeneralizedTime: YYYYMMDDHHMM[SS]
        year = int(core[0:4])
        month = int(core[4:6])
        day = int(core[6:8])
        hour = int(core[8:10])
        minute = int(core[10:12])
        sec = int(core[12:14]) if len(core) >= 14 else 0
    else:
        raise ValueError(f"Unexpected ASN.1 time tag 0x{tag:02x}.")

    return datetime(year, month, day, hour, minute, sec, tzinfo=tz).astimezone(timezone.utc)


def _parse_san_extension(ext_octets: bytes) -> list[str]:
    g_tag, g_seq, _ = _read_tlv(ext_octets, 0)
    if g_tag != 0x30:
        return []
    sans: list[str] = []
    for tag, val in _iter_children(g_seq):
        if tag == 0x82:  # dNSName
            sans.append(f"DNS:{val.decode('ascii', errors='replace')}")
        elif tag == 0x87:  # iPAddress
            if len(val) in (4, 16):
                sans.append(f"IP:{ipaddress.ip_address(val)}")
        elif tag == 0x86:  # uniformResourceIdentifier
            sans.append(f"URI:{val.decode('ascii', errors='replace')}")
        elif tag == 0x81:  # rfc822Name
            sans.append(f"Email:{val.decode('ascii', errors='replace')}")
    return sans


def classify_cert_expiry(
    not_after: datetime,
    now: datetime | None = None,
    warn_days: int = 15,
) -> tuple[str, int]:
    """Return ``(status, days_remaining)`` where ``status`` is ``'expired'``, ``'expiring_soon'``, or ``'valid'``."""
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    secs = (not_after.astimezone(timezone.utc) - ref).total_seconds()
    if secs <= 0:
        days = -int(math.floor(abs(secs) / 86400.0))
        return "expired", days
    days = int(math.ceil(secs / 86400.0))
    if secs <= warn_days * 86400:
        return "expiring_soon", days
    return "valid", days


def inspect_pem_certificate(
    pem_or_b64: str,
    now: datetime | None = None,
    warn_days: int = 15,
) -> dict[str, Any]:
    """Decode and inspect the leaf X.509 PEM certificate from raw PEM text or Base64-encoded PEM."""
    raw = (pem_or_b64 or "").strip()
    if not raw:
        return {"valid_x509": False, "error": "Certificate PEM is empty."}

    if "-----BEGIN " not in raw and not raw.lower().startswith(("http://", "https://")):
        try:
            decoded_txt = base64.b64decode(raw).decode("utf-8", errors="ignore")
            if "-----BEGIN " in decoded_txt:
                raw = decoded_txt
        except Exception:
            pass

    matches = _PEM_CERT_RE.findall(raw)
    if not matches:
        other_blocks = _PEM_ANY_BLOCK_RE.findall(raw)
        if other_blocks:
            found_label = other_blocks[0][0]
            return {
                "valid_x509": False,
                "error": f"PEM contains '{found_label}', expected 'CERTIFICATE'.",
            }
        return {"valid_x509": False, "error": "No PEM '-----BEGIN CERTIFICATE-----' block found."}

    try:
        b64_body = "".join(matches[0].split())
        if not b64_body:
            raise ValueError("PEM certificate body is empty.")
        der = base64.b64decode(b64_body, validate=True)
        outer_tag, cert_seq, end_pos = _read_tlv(der, 0)
        if outer_tag != 0x30 or end_pos != len(der):
            raise ValueError("Outer X.509 structure is not a complete ASN.1 SEQUENCE.")
        cert_children = _iter_children(cert_seq)
        if len(cert_children) < 3 or cert_children[0][0] != 0x30:
            raise ValueError("Invalid X.509 Certificate structure.")

        tbs_items = _iter_children(cert_children[0][1])
        idx = 0
        version = 1
        if idx < len(tbs_items) and tbs_items[idx][0] == 0xA0:
            v_tag, v_val, _ = _read_tlv(tbs_items[idx][1], 0)
            if v_tag == 0x02 and v_val:
                version = int.from_bytes(v_val, "big") + 1
            idx += 1

        serial_bytes = tbs_items[idx][1]
        serial_hex = ":".join(f"{b:02X}" for b in serial_bytes.lstrip(b"\x00") or b"\x00")
        idx += 1

        sig_alg_items = _iter_children(tbs_items[idx][1])
        sig_oid = _decode_oid(sig_alg_items[0][1]) if sig_alg_items and sig_alg_items[0][0] == 0x06 else ""
        sig_alg = _OID_SIG_ALGORITHMS.get(sig_oid, sig_oid or "Unknown")
        idx += 1

        issuer_dn, issuer_attrs = _parse_x509_name(tbs_items[idx][1])
        idx += 1

        val_items = _iter_children(tbs_items[idx][1])
        not_before = _parse_asn1_time(val_items[0][0], val_items[0][1])
        not_after = _parse_asn1_time(val_items[1][0], val_items[1][1])
        idx += 1

        subject_dn, subject_attrs = _parse_x509_name(tbs_items[idx][1])
        idx += 1

        spki_items = _iter_children(tbs_items[idx][1])
        pub_alg = "Unknown"
        if spki_items and spki_items[0][0] == 0x30:
            alg_parts = _iter_children(spki_items[0][1])
            if alg_parts and alg_parts[0][0] == 0x06:
                pk_oid = _decode_oid(alg_parts[0][1])
                base_pk = _OID_PUBKEY_ALGORITHMS.get(pk_oid, pk_oid)
                if base_pk == "EC" and len(alg_parts) >= 2 and alg_parts[1][0] == 0x06:
                    curve_oid = _decode_oid(alg_parts[1][1])
                    pub_alg = f"EC ({_OID_EC_CURVES.get(curve_oid, curve_oid)})"
                else:
                    pub_alg = base_pk
        idx += 1

        sans: list[str] = []
        is_ca = False
        while idx < len(tbs_items):
            ext_tag, ext_payload = tbs_items[idx]
            idx += 1
            if ext_tag == 0xA3:
                seq_tag, ext_seq, _ = _read_tlv(ext_payload, 0)
                if seq_tag == 0x30:
                    for item_tag, ext_entry in _iter_children(ext_seq):
                        if item_tag != 0x30:
                            continue
                        ep = _iter_children(ext_entry)
                        if len(ep) < 2 or ep[0][0] != 0x06:
                            continue
                        e_oid = _decode_oid(ep[0][1])
                        oct_bytes = ep[-1][1] if ep[-1][0] == 0x04 else b""
                        if e_oid == "2.5.29.17" and oct_bytes:
                            sans = _parse_san_extension(oct_bytes)
                        elif e_oid == "2.5.29.19" and oct_bytes:
                            bc_tag, bc_seq, _ = _read_tlv(oct_bytes, 0)
                            if bc_tag == 0x30:
                                bc_children = _iter_children(bc_seq)
                                if bc_children and bc_children[0][0] == 0x01 and bc_children[0][1] != b"\x00":
                                    is_ca = True

        status, days_remaining = classify_cert_expiry(not_after, now=now, warn_days=warn_days)
        cn_list = subject_attrs.get("CN") or []
        issuer_cn_list = issuer_attrs.get("CN") or []
        sha256_fp = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest()[:16]) + "..."

        return {
            "valid_x509": True,
            "error": None,
            "chain_length": len(matches),
            "version": f"v{version}",
            "common_name": cn_list[0] if cn_list else "",
            "subject_dn": subject_dn,
            "issuer_common_name": issuer_cn_list[0] if issuer_cn_list else "",
            "issuer_dn": issuer_dn,
            "serial_number": serial_hex,
            "signature_algorithm": sig_alg,
            "public_key_algorithm": pub_alg,
            "not_before": not_before.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "not_after": not_after.strftime("%Y-%m-%d %H:%M:%S UTC"),
            "not_before_iso": not_before.isoformat(),
            "not_after_iso": not_after.isoformat(),
            "expiry_status": status,
            "days_remaining": days_remaining,
            "sans": sans,
            "is_ca": is_ca,
            "sha256_prefix": sha256_fp,
        }
    except Exception as exc:
        return {
            "valid_x509": False,
            "error": f"Unable to parse X.509 DER structure: {exc}",
        }


def get_tls_profile_expiry_status(
    profile_rec: dict[str, Any],
    now: datetime | None = None,
    warn_days: int = 15,
) -> dict[str, Any] | None:
    """Evaluate expiry status for a saved ``certificates`` profile record (returns ``None`` for keys)."""
    data = profile_rec.get("data") or {}
    asset_type = str(data.get("type") or profile_rec.get("subtype") or "certificate").strip().lower()
    if asset_type == "key":
        return None

    raw_content = str(((data.get("contents") or {}).get("content")) or "").strip()
    if raw_content and not raw_content.lower().startswith(("http://", "https://")):
        info = inspect_pem_certificate(raw_content, now=now, warn_days=warn_days)
        if info.get("valid_x509"):
            return info

    # Fallback to cached cert_info in ui_meta (e.g. for Source-of-Truth URL certificates inspected earlier)
    cached = (profile_rec.get("ui_meta") or {}).get("cert_info")
    if isinstance(cached, dict) and cached.get("not_after_iso"):
        try:
            na = datetime.fromisoformat(str(cached["not_after_iso"]))
            status, days_rem = classify_cert_expiry(na, now=now, warn_days=warn_days)
            merged = dict(cached)
            merged["expiry_status"] = status
            merged["days_remaining"] = days_rem
            return merged
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# Minimal DER X.509 Certificate Builder (used for valid sample PEM & tests)
# ---------------------------------------------------------------------------


def _der_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, val: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(val)) + val


def _der_oid(dotted: str) -> bytes:
    parts = [int(p) for p in dotted.split(".")]
    out = bytearray([40 * parts[0] + parts[1]])
    for arc in parts[2:]:
        if arc == 0:
            out.append(0)
        else:
            buf: list[int] = []
            v = arc
            while v > 0:
                buf.append(v & 0x7F)
                v >>= 7
            for b in reversed(buf[1:]):
                out.append(0x80 | b)
            out.append(buf[0])
    return _der_tlv(0x06, bytes(out))


def _der_utf8(text: str) -> bytes:
    return _der_tlv(0x0C, text.encode("utf-8"))


def _der_printable(text: str) -> bytes:
    return _der_tlv(0x13, text.encode("ascii"))


def _der_int(num: int) -> bytes:
    b = num.to_bytes(max(1, (num.bit_length() + 8) // 8), "big", signed=False)
    return _der_tlv(0x02, b)


def _der_time(dt: datetime) -> bytes:
    utc = dt.astimezone(timezone.utc)
    if 1950 <= utc.year <= 2049:
        return _der_tlv(0x17, utc.strftime("%y%m%d%H%M%SZ").encode("ascii"))
    return _der_tlv(0x18, utc.strftime("%Y%m%d%H%M%SZ").encode("ascii"))


def _der_name(rdns: list[tuple[str, str]]) -> bytes:
    oid_by_short = {v: k for k, v in _OID_ATTRIBUTE_NAMES.items()}
    sets: list[bytes] = []
    for k, v in rdns:
        oid = oid_by_short.get(k, k)
        val_tlv = _der_printable(v) if k == "C" and v.isascii() else _der_utf8(v)
        ava = _der_tlv(0x30, _der_oid(oid) + val_tlv)
        sets.append(_der_tlv(0x31, ava))
    return _der_tlv(0x30, b"".join(sets))


def build_synthetic_pem_certificate(
    common_name: str = "edge.example.com",
    organization: str = "NGINX Declarative Studio",
    country: str = "US",
    issuer_cn: str | None = None,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    dns_sans: list[str] | None = None,
    serial: int = 0x4E4441504901,
) -> str:
    """Construct a standards-compliant DER-encoded X.509v3 PEM certificate for samples and tests."""
    nb = (not_before or datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)).astimezone(timezone.utc)
    na = (not_after or datetime(2036, 1, 1, 0, 0, 0, tzinfo=timezone.utc)).astimezone(timezone.utc)
    subj = _der_name([("C", country), ("O", organization), ("CN", common_name)])
    iss = _der_name([("C", country), ("O", organization), ("CN", issuer_cn or f"{organization} Root CA")])

    sig_alg = _der_tlv(0x30, _der_oid("1.2.840.10045.4.3.2"))  # ECDSAwithSHA256
    validity = _der_tlv(0x30, _der_time(nb) + _der_time(na))

    # P-256 SubjectPublicKeyInfo stub (65-byte uncompressed point)
    spki_alg = _der_tlv(0x30, _der_oid("1.2.840.10045.2.1") + _der_oid("1.2.840.10045.3.1.7"))
    pub_bits = _der_tlv(0x03, b"\x00\x04" + hashlib.sha256(common_name.encode()).digest() * 2)
    spki = _der_tlv(0x30, spki_alg + pub_bits)

    sans_list = dns_sans if dns_sans is not None else [common_name]
    san_items = b"".join(_der_tlv(0x82, d.encode("ascii")) for d in sans_list)
    san_ext = _der_tlv(
        0x30,
        _der_oid("2.5.29.17") + _der_tlv(0x04, _der_tlv(0x30, san_items)),
    )
    bc_ext = _der_tlv(
        0x30,
        _der_oid("2.5.29.19") + _der_tlv(0x04, _der_tlv(0x30, b"")),
    )
    exts = _der_tlv(0xA3, _der_tlv(0x30, bc_ext + san_ext))

    version_v3 = _der_tlv(0xA0, _der_int(2))
    tbs = _der_tlv(0x30, version_v3 + _der_int(serial) + sig_alg + iss + validity + subj + spki + exts)
    sig_val = _der_tlv(0x03, b"\x00" + hashlib.sha256(tbs).digest() * 2)
    cert_der = _der_tlv(0x30, tbs + sig_alg + sig_val)

    b64 = base64.b64encode(cert_der).decode("ascii")
    wrapped = "\n".join(b64[i : i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN CERTIFICATE-----\n{wrapped}\n-----END CERTIFICATE-----"


def _validate_rsa_private_der(seq_bytes: bytes) -> int:
    items = _iter_children(seq_bytes)
    if len(items) < 9 or any(t != 0x02 for t, _ in items[:9]):
        raise ValueError("Invalid PKCS#1 RSAPrivateKey ASN.1 structure (expected 9 INTEGER components).")
    modulus = int.from_bytes(items[1][1], "big", signed=False)
    priv_exp = int.from_bytes(items[3][1], "big", signed=False)
    if modulus <= 0 or priv_exp <= 0 or modulus.bit_length() < 512:
        raise ValueError("Invalid RSA private key modulus or exponent.")
    return modulus.bit_length()


def _validate_ec_private_der(seq_bytes: bytes, fallback_curve_oid: str = "") -> str:
    items = _iter_children(seq_bytes)
    if len(items) < 2 or items[0][0] != 0x02 or items[1][0] != 0x04:
        raise ValueError("Invalid SEC1 ECPrivateKey ASN.1 structure.")
    ver = int.from_bytes(items[0][1], "big", signed=False)
    scalar = items[1][1]
    if ver != 1 or len(scalar) < 16:
        raise ValueError("Invalid EC private key version or scalar length.")
    curve_oid = fallback_curve_oid
    for tag, payload in items[2:]:
        if tag == 0xA0:
            c_tag, c_val, _ = _read_tlv(payload, 0)
            if c_tag == 0x06:
                curve_oid = _decode_oid(c_val)
    if curve_oid:
        return f"EC ({_OID_EC_CURVES.get(curve_oid, curve_oid)})"
    return "EC"


def inspect_pem_private_key(pem_or_b64: str) -> dict[str, Any]:
    """Decode and validate an unencrypted PEM private key (PKCS#8, PKCS#1 RSA, SEC1 EC, or OpenSSL DSA)."""
    raw = (pem_or_b64 or "").strip()
    if not raw:
        return {"valid_key": False, "error": "Private key PEM is empty."}

    if "-----BEGIN " not in raw and not raw.lower().startswith(("http://", "https://")):
        try:
            decoded_txt = base64.b64decode(raw).decode("utf-8", errors="ignore")
            if "-----BEGIN " in decoded_txt:
                raw = decoded_txt
        except Exception:
            pass

    blocks = _PEM_ANY_BLOCK_RE.findall(raw)
    if not blocks:
        return {
            "valid_key": False,
            "error": "No PEM private key block ('-----BEGIN PRIVATE KEY-----') found.",
        }

    # Skip optional EC PARAMETERS block if bundled before EC PRIVATE KEY
    selected_label = ""
    selected_body = ""
    for lbl, body in blocks:
        if lbl == "EC PARAMETERS":
            continue
        selected_label = lbl.strip()
        selected_body = body
        break

    if not selected_label:
        return {"valid_key": False, "error": "PEM contains only EC PARAMETERS without a private key block."}

    if selected_label == "CERTIFICATE":
        return {"valid_key": False, "error": "PEM contains an X.509 CERTIFICATE, expected a PRIVATE KEY."}
    if selected_label == "ENCRYPTED PRIVATE KEY" or "Proc-Type:" in selected_body or "DEK-Info:" in selected_body:
        return {
            "valid_key": False,
            "error": "Encrypted PEM private keys are not supported; provide an unencrypted PEM private key.",
        }
    if selected_label not in ("PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "DSA PRIVATE KEY"):
        return {
            "valid_key": False,
            "error": f"Unsupported PEM block '{selected_label}' — expected PRIVATE KEY, RSA PRIVATE KEY, or EC PRIVATE KEY.",
        }

    try:
        b64_clean = "".join(selected_body.split())
        if not b64_clean:
            raise ValueError("PEM private key body is empty.")
        der = base64.b64decode(b64_clean, validate=True)
        outer_tag, outer_seq, end_pos = _read_tlv(der, 0)
        if outer_tag != 0x30 or end_pos != len(der):
            raise ValueError("Outer private key DER structure is not a complete ASN.1 SEQUENCE.")

        key_format = "PKCS#8"
        key_alg = "Unknown"

        if selected_label == "PRIVATE KEY":
            top = _iter_children(outer_seq)
            if len(top) < 3 or top[0][0] != 0x02 or top[1][0] != 0x30 or top[2][0] != 0x04:
                raise ValueError("Invalid PKCS#8 PrivateKeyInfo ASN.1 structure.")
            ver = int.from_bytes(top[0][1], "big", signed=False)
            if ver not in (0, 1):
                raise ValueError(f"Unsupported PKCS#8 version {ver}.")
            alg_items = _iter_children(top[1][1])
            if not alg_items or alg_items[0][0] != 0x06:
                raise ValueError("Missing algorithm OID in PKCS#8 PrivateKeyInfo.")
            alg_oid = _decode_oid(alg_items[0][1])
            priv_octets = top[2][1]
            if not priv_octets:
                raise ValueError("Empty privateKey payload in PKCS#8 structure.")

            if alg_oid in ("1.2.840.113549.1.1.1", "1.2.840.113549.1.1.10"):
                in_tag, in_seq, in_end = _read_tlv(priv_octets, 0)
                if in_tag != 0x30 or in_end != len(priv_octets):
                    raise ValueError("Invalid inner RSAPrivateKey inside PKCS#8.")
                bits = _validate_rsa_private_der(in_seq)
                key_alg = f"RSA ({bits}-bit)"
            elif alg_oid == "1.2.840.10045.2.1":
                curve_oid = _decode_oid(alg_items[1][1]) if len(alg_items) >= 2 and alg_items[1][0] == 0x06 else ""
                in_tag, in_seq, in_end = _read_tlv(priv_octets, 0)
                if in_tag != 0x30 or in_end != len(priv_octets):
                    raise ValueError("Invalid inner ECPrivateKey inside PKCS#8.")
                key_alg = _validate_ec_private_der(in_seq, fallback_curve_oid=curve_oid)
            elif alg_oid in ("1.3.101.112", "1.3.101.113"):
                in_tag, in_oct, in_end = _read_tlv(priv_octets, 0)
                expected_len = 32 if alg_oid == "1.3.101.112" else 57
                if in_tag != 0x04 or in_end != len(priv_octets) or len(in_oct) != expected_len:
                    raise ValueError("Invalid CurvePrivateKey scalar inside PKCS#8.")
                key_alg = "Ed25519" if alg_oid == "1.3.101.112" else "Ed448"
            elif alg_oid == "1.2.840.10040.4.1":
                in_tag, in_int, in_end = _read_tlv(priv_octets, 0)
                if in_tag != 0x02 or in_end != len(priv_octets) or not in_int:
                    raise ValueError("Invalid DSA private scalar inside PKCS#8.")
                key_alg = "DSA"
            else:
                key_alg = _OID_PUBKEY_ALGORITHMS.get(alg_oid, alg_oid)

        elif selected_label == "RSA PRIVATE KEY":
            key_format = "PKCS#1"
            bits = _validate_rsa_private_der(outer_seq)
            key_alg = f"RSA ({bits}-bit)"

        elif selected_label == "EC PRIVATE KEY":
            key_format = "SEC1"
            key_alg = _validate_ec_private_der(outer_seq)

        elif selected_label == "DSA PRIVATE KEY":
            key_format = "OpenSSL DSA"
            items = _iter_children(outer_seq)
            if len(items) != 6 or any(t != 0x02 for t, _ in items):
                raise ValueError("Invalid OpenSSL DSAPrivateKey ASN.1 structure.")
            key_alg = "DSA"

        sha256_fp = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest()[:16]) + "..."
        return {
            "valid_key": True,
            "error": None,
            "pem_type": selected_label,
            "format": key_format,
            "key_algorithm": key_alg,
            "sha256_prefix": sha256_fp,
        }
    except Exception as exc:
        return {
            "valid_key": False,
            "error": f"Unable to parse PEM private key: {exc}",
        }


def build_synthetic_pem_private_key(seed: str = "edge.example.com") -> str:
    """Construct a standards-compliant PKCS#8 DER-encoded EC P-256 PEM private key for samples and tests."""
    scalar = hashlib.sha256(f"nd-privkey:{seed}".encode("utf-8")).digest()
    ec_priv = _der_tlv(0x30, _der_int(1) + _der_tlv(0x04, scalar))
    alg_id = _der_tlv(0x30, _der_oid("1.2.840.10045.2.1") + _der_oid("1.2.840.10045.3.1.7"))
    pkcs8_der = _der_tlv(0x30, _der_int(0) + alg_id + _der_tlv(0x04, ec_priv))
    b64 = base64.b64encode(pkcs8_der).decode("ascii")
    wrapped = "\n".join(b64[i : i + 64] for i in range(0, len(b64), 64))
    return f"-----BEGIN PRIVATE KEY-----\n{wrapped}\n-----END PRIVATE KEY-----"
