"""NGINX Plus R33+ JWT subscription license inspector and expiration classifier."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from typing import Any

from app.cert_inspector import classify_cert_expiry

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def normalize_jwt_token(raw_token: str) -> str:
    """Strip whitespace and line breaks from a pasted NGINX JWT license token."""
    return re.sub(r"\s+", "", raw_token or "")


def _decode_b64_json_segment(segment: str, label: str) -> dict[str, Any]:
    """Decode a Base64 or Base64URL JWT segment into a JSON object (equivalent to ``@base64d | fromjson``)."""
    norm = (segment or "").replace("+", "-").replace("/", "_").rstrip("=")
    if not norm or not _B64URL_RE.match(norm):
        raise ValueError(f"Invalid {label}: contains non-Base64 characters.")
    padded = norm + ("=" * (-len(norm) % 4))
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:
        raise ValueError(f"Invalid {label}: Base64 decoding failed ({exc}).") from exc
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid {label}: decoded bytes are not valid UTF-8.") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid {label}: decoded content is not valid JSON ({exc.msg}).") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Invalid {label}: expected a JSON object.")
    return parsed


def _parse_epoch_seconds(raw_val: Any) -> int | None:
    """Convert an integer/float/numeric-string Unix epoch timestamp into integer seconds."""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, (int, float)):
        return int(raw_val)
    if isinstance(raw_val, str) and raw_val.strip().isdigit():
        return int(raw_val.strip())
    return None


def format_epoch_utc(epoch_sec: int) -> str:
    """Format a Unix epoch timestamp into a human-readable UTC date string."""
    dt = datetime.fromtimestamp(epoch_sec, tz=timezone.utc)
    return dt.strftime("%a, %d %b %Y %H:%M:%S UTC")


def inspect_nginx_license_jwt(
    raw_token: str,
    now: datetime | None = None,
    warn_days: int = 15,
) -> dict[str, Any]:
    """Parse an NGINX Plus JWT license token (``split(".")[1] | @base64d | fromjson``)
    and compute its expiration date from ``f5_sat`` (with fallback to ``exp``)."""
    clean_token = normalize_jwt_token(raw_token)
    if not clean_token:
        return {
            "has_token": False,
            "valid_jwt": True,
            "error": None,
            "token": "",
            "header": {},
            "claims": {},
            "alg": "",
            "sub": "",
            "iss": "",
            "aud": "",
            "jti": "",
            "f5_order_type": "",
            "issued_at_epoch": None,
            "issued_at_date": "",
            "expiration_claim": "",
            "expiration_epoch": None,
            "expiration_date": "",
            "expiration_iso": "",
            "expiry_status": "none",
            "days_remaining": None,
        }

    parts = clean_token.split(".")
    if len(parts) != 3 or not parts[0] or not parts[1]:
        return {
            "has_token": True,
            "valid_jwt": False,
            "error": "Invalid JWT license format: expected 3 dot-separated segments (header.payload.signature).",
            "token": clean_token,
        }

    try:
        header = _decode_b64_json_segment(parts[0], "JWT header")
        claims = _decode_b64_json_segment(parts[1], "JWT payload")
    except ValueError as exc:
        return {
            "has_token": True,
            "valid_jwt": False,
            "error": str(exc),
            "token": clean_token,
        }

    exp_claim = ""
    exp_epoch = _parse_epoch_seconds(claims.get("f5_sat"))
    if exp_epoch is not None:
        exp_claim = "f5_sat"
    else:
        exp_epoch = _parse_epoch_seconds(claims.get("exp"))
        if exp_epoch is not None:
            exp_claim = "exp"

    expiration_date = ""
    expiration_iso = ""
    expiry_status = "no_expiry"
    days_remaining: int | None = None
    if exp_epoch is not None:
        try:
            exp_dt = datetime.fromtimestamp(exp_epoch, tz=timezone.utc)
            expiration_date = exp_dt.strftime("%a, %d %b %Y %H:%M:%S UTC")
            expiration_iso = exp_dt.isoformat()
            expiry_status, days_remaining = classify_cert_expiry(exp_dt, now=now, warn_days=warn_days)
        except (OSError, OverflowError, ValueError) as exc:
            return {
                "has_token": True,
                "valid_jwt": False,
                "error": f"Invalid expiration timestamp in claim '{exp_claim}': {exc}",
                "token": clean_token,
            }

    iat_epoch = _parse_epoch_seconds(claims.get("iat"))
    issued_at_date = ""
    if iat_epoch is not None:
        try:
            issued_at_date = format_epoch_utc(iat_epoch)
        except (OSError, OverflowError, ValueError):
            issued_at_date = ""

    raw_aud = claims.get("aud")
    if isinstance(raw_aud, list):
        aud_str = ", ".join(str(x) for x in raw_aud if str(x))
    else:
        aud_str = str(raw_aud or "")

    return {
        "has_token": True,
        "valid_jwt": True,
        "error": None,
        "token": clean_token,
        "header": header,
        "claims": claims,
        "alg": str(header.get("alg") or ""),
        "sub": str(claims.get("sub") or ""),
        "iss": str(claims.get("iss") or ""),
        "aud": aud_str,
        "jti": str(claims.get("jti") or ""),
        "f5_order_type": str(claims.get("f5_order_type") or ""),
        "issued_at_epoch": iat_epoch,
        "issued_at_date": issued_at_date,
        "expiration_claim": exp_claim,
        "expiration_epoch": exp_epoch,
        "expiration_date": expiration_date,
        "expiration_iso": expiration_iso,
        "expiry_status": expiry_status,
        "days_remaining": days_remaining,
    }


def get_license_record_expiry_status(
    lic_rec: dict[str, Any] | None,
    now: datetime | None = None,
    warn_days: int = 15,
) -> dict[str, Any] | None:
    """Inspect a saved Redis license record and return its decoded JWT / expiry info if a token is set."""
    if not isinstance(lic_rec, dict):
        return None
    raw_tok = str((lic_rec.get("data") or {}).get("token") or "")
    if not raw_tok.strip():
        return None
    return inspect_nginx_license_jwt(raw_tok, now=now, warn_days=warn_days)


def build_sample_nginx_license_jwt(
    *,
    f5_sat: int = 1893456000,
    iat: int = 1726784928,
    sub: str = "FNI-970000de-b93a-4465-b07b-514a00000058",
    iss: str = "F5 Inc.",
    aud: str = "urn: f5:teem",
    jti: str = "8a000070-76d6-11ef-9d89-e959a8000065",
    f5_order_type: str = "paid",
) -> str:
    """Construct a synthetic NGINX Plus JWT token for UI demonstration and unit testing."""

    def _b64u(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    hdr = {"alg": "ES256", "typ": "JWT"}
    payload = {
        "sub": sub,
        "iat": iat,
        "iss": iss,
        "aud": aud,
        "jti": jti,
        "f5_order_type": f5_order_type,
        "f5_sat": f5_sat,
    }
    sig = base64.urlsafe_b64encode(b"sample-nginx-plus-license-signature").decode("ascii").rstrip("=")
    return f"{_b64u(hdr)}.{_b64u(payload)}.{sig}"
