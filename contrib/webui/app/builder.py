"""v5.7 Declaration compiler for Output Profiles, Reusable Profiles, API Gateway, and Reverse Proxy/LB."""

from __future__ import annotations

import base64
import copy
import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from app.license_inspector import inspect_nginx_license_jwt, normalize_jwt_token
from app.openapi_validator import validate_openapi_source
from app.schemas_v57 import (
    ALPHANUM_REGEXP,
    Authentication_Client,
    Authentication_Server,
    Authorization,
    CacheProfile,
    ConfigDeclaration,
    Declaration,
    HttpLogFormat,
    L4LogFormat,
    License,
    Log,
    LogProfile,
    NGINXPolicy,
    NjsFile,
    Output,
    RateLimitItem,
    Resolver,
    TLSCertificate,
    encode_b64,
    is_base64,
    validate_declaration_semantics,
)
from app.store import RedisStore


class DeclarationValidationError(ValueError):
    """Validation error carrying the current unvalidated draft declaration for live UI preview."""

    def __init__(self, message: str, draft_declaration: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.draft_declaration = draft_declaration


def _clean_empty(obj: Any) -> Any:
    """Remove None fields while preserving valid booleans, zeros, and required keys."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if v is None:
                continue
            cv = _clean_empty(v)
            cleaned[k] = cv
        return cleaned
    if isinstance(obj, list):
        return [_clean_empty(i) for i in obj if i is not None]
    return obj


def _to_sot_object(raw_content: str, server_auth_profile: str = "") -> dict[str, Any]:
    """Build a valid ``ObjectFromSourceOfTruth`` from raw text, Base64, or HTTP(S) URL."""
    val = (raw_content or "").strip()
    if not val:
        return {"content": ""}
    is_url = val.lower().startswith(("http://", "https://"))
    if is_url or is_base64(val):
        encoded = val
    else:
        encoded = encode_b64(val)
    out: dict[str, Any] = {"content": encoded}
    if is_url and server_auth_profile.strip():
        out["authentication"] = [{"profile": server_auth_profile.strip()}]
    return out


def build_sot_auth_headers(server_auth_data: dict[str, Any] | None) -> dict[str, str]:
    """Construct HTTP request headers from a ``.declaration.authentication.server[]`` profile."""
    headers: dict[str, str] = {}
    if not server_auth_data or str(server_auth_data.get("type") or "").lower() != "token":
        return headers
    token_cfg = server_auth_data.get("token") or {}
    ttype = str(token_cfg.get("type") or "").lower()
    tok = str(token_cfg.get("token") or "")
    if ttype == "bearer" and tok:
        headers["Authorization"] = f"Bearer {tok}"
    elif ttype == "header":
        loc = str(token_cfg.get("location") or "").strip()
        if loc and tok:
            headers[loc] = tok
    elif ttype == "basic":
        user = str(token_cfg.get("username") or "")
        enc_pw = str(token_cfg.get("password") or "")
        try:
            raw_pw = base64.b64decode(enc_pw).decode("utf-8") if is_base64(enc_pw) else enc_pw
        except Exception:
            raw_pw = enc_pw
        b64_creds = base64.b64encode(f"{user}:{raw_pw}".encode("utf-8")).decode("utf-8")
        headers["Authorization"] = f"Basic {b64_creds}"
    return headers


def fetch_sot_text(
    url: str,
    store: RedisStore | None = None,
    server_auth_profile: str = "",
    timeout: float = 8.0,
) -> str:
    """Fetch remote text from a Source-of-Truth URL using an optional Redis server auth profile."""
    clean_url = (url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        raise ValueError("Source of Truth URL must start with http:// or https://")
    headers: dict[str, str] = {}
    if store and server_auth_profile.strip():
        rec = store.resolve_profile("authentication", server_auth_profile.strip(), subtype="server")
        if not rec:
            raise ValueError(f"Upstream / SoT authentication profile '{server_auth_profile}' not found in Redis.")
        headers = build_sot_auth_headers(rec.get("data"))
    resp = httpx.get(clean_url, headers=headers, timeout=timeout, follow_redirects=True, verify=False)
    resp.raise_for_status()
    return resp.text


def parse_waf_log_profile_json(raw_json_str: str, fallback_name: str = "") -> dict[str, Any]:
    """Parse either a native F5 App Protect Log Profile JSON or a Declarative v5.7 LogProfile JSON."""
    text = (raw_json_str or "").strip()
    if not text:
        raise ValueError("WAF Log Profile JSON cannot be empty.")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid WAF Log Profile JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("WAF Log Profile JSON must be a JSON object.")

    if parsed.get("type") == "app_protect" and isinstance(parsed.get("app_protect"), dict):
        ap_dict = dict(parsed["app_protect"])
        if fallback_name.strip() and not ap_dict.get("name"):
            ap_dict["name"] = fallback_name.strip()
        validated = LogProfile.model_validate({"type": "app_protect", "app_protect": ap_dict})
        return _clean_empty(validated.model_dump(exclude_none=True))

    if "filter" in parsed or "content" in parsed:
        # Native F5 WAF / App Protect Log Profile JSON format
        filt = parsed.get("filter") if isinstance(parsed.get("filter"), dict) else {}
        cont = parsed.get("content") if isinstance(parsed.get("content"), dict) else {}
        esc_from = ""
        esc_to = ""
        if isinstance(cont.get("escaping_characters"), list):
            for pair in cont["escaping_characters"]:
                if isinstance(pair, dict):
                    esc_from += str(pair.get("from") or "")
                    esc_to += str(pair.get("to") or "")
        ap_mapped: dict[str, Any] = {
            "name": str(fallback_name.strip() or parsed.get("name") or "").strip(),
            "format": str(cont.get("format") or "default"),
            "format_string": str(cont.get("format_string") or ""),
            "type": str(filt.get("request_type") or "blocked"),
            "max_request_size": str(cont.get("max_request_size") or "any"),
            "max_message_size": str(cont.get("max_message_size") or "5k"),
            "escaping_characters_from": esc_from,
            "escaping_characters_to": esc_to,
            "list_prefix": str(cont.get("list_prefix") or ""),
            "list_delimiter": str(cont.get("list_delimiter") or ","),
            "list_suffix": str(cont.get("list_suffix") or ""),
        }
        validated_nat = LogProfile.model_validate({"type": "app_protect", "app_protect": ap_mapped})
        return _clean_empty(validated_nat.model_dump(exclude_none=True))

    # Direct AppProtectLogProfile fields JSON
    ap_direct = dict(parsed)
    if fallback_name.strip() and not ap_direct.get("name"):
        ap_direct["name"] = fallback_name.strip()
    validated_dir = LogProfile.model_validate({"type": "app_protect", "app_protect": ap_direct})
    return _clean_empty(validated_dir.model_dump(exclude_none=True))


# ---------------------------------------------------------------------------
# 1. Output Profile Builder (.output)
# ---------------------------------------------------------------------------


def build_and_validate_license(
    payload: dict[str, Any],
    *,
    strict_jwt: bool = False,
) -> dict[str, Any]:
    """Normalize and validate an ``.output.license`` object for NGINX Declarative API v5.7."""
    lic_clean = {k: v for k, v in (payload or {}).items() if not str(k).startswith("_")}
    clean_token = normalize_jwt_token(str(lic_clean.get("token") or ""))
    if strict_jwt and clean_token:
        jwt_info = inspect_nginx_license_jwt(clean_token)
        if not jwt_info.get("valid_jwt"):
            raise ValueError(str(jwt_info.get("error") or "Invalid NGINX JWT license token."))

    candidate = {
        "endpoint": str(lic_clean.get("endpoint") or "product.connect.nginx.com").strip()
        or "product.connect.nginx.com",
        "token": clean_token,
        "ssl_verify": bool(lic_clean.get("ssl_verify", True)),
        "grace_period": bool(lic_clean.get("grace_period", False)),
        "proxy": str(lic_clean.get("proxy") or "").strip(),
        "proxy_username": str(lic_clean.get("proxy_username") or "").strip(),
        "proxy_password": str(lic_clean.get("proxy_password") or ""),
    }
    validated = License.model_validate(candidate)
    return _clean_empty(validated.model_dump(exclude_none=True))


def build_and_validate_output(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize and validate an ``.output`` object for v5.7 (NMS or NGINX One Console)."""
    out_type = str(payload.get("type") or "").strip().lower()
    result: dict[str, Any] = {
        "type": out_type,
        "synchronous": bool(payload.get("synchronous", True)),
    }

    if out_type == "nms":
        nms_in = payload.get("nms") or {}
        modules = [str(m).strip() for m in (nms_in.get("modules") or []) if str(m).strip()]
        nms_obj: dict[str, Any] = {
            "url": str(nms_in.get("url") or "").strip(),
            "username": str(nms_in.get("username") or "").strip(),
            "password": str(nms_in.get("password") or ""),
            "instancegroup": str(nms_in.get("instancegroup") or "").strip(),
            "synctime": int(nms_in.get("synctime") or 0),
        }
        if modules:
            nms_obj["modules"] = modules
        result["nms"] = nms_obj
    elif out_type == "nginxone":
        n1_in = payload.get("nginxone") or {}
        modules = [str(m).strip() for m in (n1_in.get("modules") or []) if str(m).strip()]
        n1_obj: dict[str, Any] = {
            "url": str(n1_in.get("url") or "").strip(),
            "namespace": str(n1_in.get("namespace") or "").strip(),
            "token": str(n1_in.get("token") or ""),
            "configsyncgroup": str(n1_in.get("configsyncgroup") or "").strip(),
            "synctime": int(n1_in.get("synctime") or 0),
        }
        if modules:
            n1_obj["modules"] = modules
        result["nginxone"] = n1_obj

    lic_in = payload.get("license")
    if isinstance(lic_in, dict) and lic_in.get("_enabled") is not False:
        lic_clean = {k: v for k, v in lic_in.items() if not str(k).startswith("_")}
        if lic_clean:
            result["license"] = build_and_validate_license(lic_clean, strict_jwt=False)

    validated = Output.model_validate(result)
    return _clean_empty(validated.model_dump(exclude_none=True))


# ---------------------------------------------------------------------------
# 2. Reusable Profile Validators
# ---------------------------------------------------------------------------


def validate_reusable_profile(category: str, subtype: str, data: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Validate a reusable profile for *category* and return ``(profile_name, resolved_subtype, clean_dict)``."""
    cleaned_in = {k: v for k, v in data.items() if v is not None and not str(k).startswith("_")}

    if category == "authentication":
        st = (subtype or ("server" if cleaned_in.get("type") == "token" else "client")).strip().lower()
        if st == "server":
            model = Authentication_Server.model_validate(cleaned_in)
            return model.name, "server", _clean_empty(model.model_dump(exclude_none=True))
        model_c = Authentication_Client.model_validate(cleaned_in)
        return model_c.name, "client", _clean_empty(model_c.model_dump(exclude_none=True))

    if category == "authorization":
        model_az = Authorization.model_validate(cleaned_in)
        return model_az.name, "jwt", _clean_empty(model_az.model_dump(exclude_none=True))

    if category == "rate_limit":
        model_rl = RateLimitItem.model_validate(cleaned_in)
        return model_rl.name, "http_rate_limit", _clean_empty(model_rl.model_dump(exclude_none=True))

    if category == "resolvers":
        model_res = Resolver.model_validate(cleaned_in)
        return model_res.name, "dns_resolver", _clean_empty(model_res.model_dump(exclude_none=True))

    if category == "waf":
        st = (subtype or ("log_profile" if ("app_protect" in cleaned_in or "raw_json" in cleaned_in) else "policy")).strip().lower()
        if st == "log_profile":
            if "raw_json" in cleaned_in:
                parsed_lp = parse_waf_log_profile_json(
                    str(cleaned_in["raw_json"]),
                    fallback_name=str(cleaned_in.get("name") or ""),
                )
                lp_name = parsed_lp["app_protect"]["name"]
                return lp_name, "log_profile", parsed_lp
            model_lp = LogProfile.model_validate(cleaned_in)
            lp_name = model_lp.app_protect.name if model_lp.app_protect else "waf_log"
            return lp_name, "log_profile", _clean_empty(model_lp.model_dump(exclude_none=True))

        # Normalize WAF policy version contents (allow raw JSON or URL -> ObjectFromSourceOfTruth)
        versions_in = cleaned_in.get("versions") or []
        norm_versions = []
        for ver in versions_in:
            vcopy = dict(ver)
            raw_contents = vcopy.get("contents")
            raw_str = ""
            sauth = ""
            if isinstance(raw_contents, str):
                raw_str = raw_contents.strip()
            elif isinstance(raw_contents, dict) and "content" in raw_contents:
                raw_str = str(raw_contents.get("content") or "").strip()
                sauth = (
                    raw_contents["authentication"][0].get("profile", "")
                    if raw_contents.get("authentication")
                    else ""
                )
            if raw_str and not raw_str.lower().startswith(("http://", "https://")) and not is_base64(raw_str):
                try:
                    parsed_pol_json = json.loads(raw_str)
                    if not isinstance(parsed_pol_json, dict):
                        raise ValueError("WAF policy JSON must be a JSON object.")
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid WAF policy JSON in version '{vcopy.get('tag', '')}': {exc}") from exc
            vcopy["contents"] = _to_sot_object(raw_str, server_auth_profile=sauth)
            norm_versions.append(vcopy)
        cleaned_in["type"] = cleaned_in.get("type") or "app_protect"
        cleaned_in["versions"] = norm_versions
        model_pol = NGINXPolicy.model_validate(cleaned_in)
        vtags = {v.tag for v in (model_pol.versions or []) if v.tag}
        if model_pol.active_tag and model_pol.active_tag not in vtags:
            raise ValueError(
                f"WAF policy active_tag '{model_pol.active_tag}' must match one of the defined version tags {sorted(vtags)}"
            )
        return model_pol.name, "policy", _clean_empty(model_pol.model_dump(exclude_none=True))

    if category == "certificates":
        from app.cert_inspector import inspect_pem_certificate, inspect_pem_private_key

        ccopy = dict(cleaned_in)
        asset_kind = str(ccopy.get("type") or subtype or "certificate").strip().lower()
        raw_cert_source = ""
        if isinstance(ccopy.get("contents"), str):
            raw_cert_source = ccopy["contents"].strip()
            ccopy["contents"] = _to_sot_object(ccopy["contents"])
        elif isinstance(ccopy.get("contents"), dict) and "content" in ccopy["contents"]:
            raw_cert_source = str(ccopy["contents"].get("content") or "").strip()
            sauth = (
                ccopy["contents"]["authentication"][0].get("profile", "")
                if ccopy["contents"].get("authentication")
                else ""
            )
            ccopy["contents"] = _to_sot_object(raw_cert_source, sauth)
        if not raw_cert_source:
            raise ValueError("TLS PEM content or Source-of-Truth URL cannot be empty.")
        if not raw_cert_source.lower().startswith(("http://", "https://")):
            if asset_kind == "key":
                key_check = inspect_pem_private_key(raw_cert_source)
                if not key_check.get("valid_key"):
                    raise ValueError(f"Invalid TLS private key PEM: {key_check.get('error')}")
            else:
                cert_check = inspect_pem_certificate(raw_cert_source)
                if not cert_check.get("valid_x509"):
                    raise ValueError(f"Invalid TLS certificate PEM: {cert_check.get('error')}")
        model_cert = TLSCertificate.model_validate(ccopy)
        return model_cert.name, model_cert.type, _clean_empty(model_cert.model_dump(exclude_none=True))

    if category == "cache":
        model_ca = CacheProfile.model_validate(cleaned_in)
        return model_ca.name, "http_cache", _clean_empty(model_ca.model_dump(exclude_none=True))

    if category == "logging":
        prof_name = str(cleaned_in.get("name") or "").strip()
        if not prof_name or not re.search(ALPHANUM_REGEXP, prof_name):
            raise ValueError(f"Invalid log profile name [{prof_name}] should match regexp {ALPHANUM_REGEXP}")
        scope = str(subtype or cleaned_in.get("scope") or "http").strip().lower()
        if scope not in ("http", "stream"):
            raise ValueError(f"Invalid log profile scope [{scope}] must be 'http' or 'stream'")
        raw_log = cleaned_in.get("log")
        if not isinstance(raw_log, dict) or (not raw_log.get("access") and not raw_log.get("error")):
            raise ValueError("Log profile must configure at least an Access Log or an Error Log.")
        validated_log = Log.model_validate(raw_log)
        clean_log = _clean_empty(validated_log.model_dump(exclude_none=True))
        result_log_prof: dict[str, Any] = {
            "name": prof_name,
            "scope": scope,
            "log": clean_log,
        }
        raw_lf = cleaned_in.get("logformat")
        if isinstance(raw_lf, dict) and str(raw_lf.get("name") or "").strip():
            lf_cls = L4LogFormat if scope == "stream" else HttpLogFormat
            validated_lf = lf_cls.model_validate(raw_lf)
            result_log_prof["logformat"] = _clean_empty(validated_lf.model_dump(exclude_none=True))
        return prof_name, scope, result_log_prof

    if category == "njs":
        ncopy = dict(cleaned_in)
        raw_file = ncopy.get("file")
        if raw_file is None and "content" in ncopy:
            raw_file = ncopy.pop("content")
        if isinstance(raw_file, str):
            raw_txt = raw_file.strip()
            if not raw_txt:
                raise ValueError("NGINX JavaScript (njs) code or Source-of-Truth URL cannot be empty.")
            ncopy["file"] = _to_sot_object(raw_txt, str(ncopy.pop("server_auth", "") or ""))
        elif isinstance(raw_file, dict):
            raw_txt = str(raw_file.get("content") or "").strip()
            if not raw_txt:
                raise ValueError("NGINX JavaScript (njs) code or Source-of-Truth URL cannot be empty.")
            sauth = (
                raw_file["authentication"][0].get("profile", "")
                if raw_file.get("authentication")
                else ""
            )
            ncopy["file"] = _to_sot_object(raw_txt, sauth)
        else:
            raise ValueError("NGINX JavaScript (njs) profile requires a 'file' object or 'content' string.")
        model_njs = NjsFile.model_validate(ncopy)
        return model_njs.name, "njs", _clean_empty(model_njs.model_dump(exclude_none=True))

    raise ValueError(f"Unknown profile category '{category}'.")


# ---------------------------------------------------------------------------
# 3. Profile Bundler Helper (resolves referenced profiles from Redis Store)
# ---------------------------------------------------------------------------


class _ProfileAccumulator:
    """Collects referenced reusable profiles from Redis and injects them into ``.declaration``."""

    def __init__(self, store: RedisStore) -> None:
        self.store = store
        self.resolvers: dict[str, dict[str, Any]] = {}
        self.auth_client: dict[str, dict[str, Any]] = {}
        self.auth_server: dict[str, dict[str, Any]] = {}
        self.authorization: dict[str, dict[str, Any]] = {}
        self.rate_limits: dict[str, dict[str, Any]] = {}
        self.waf_policies: dict[str, dict[str, Any]] = {}
        self.waf_log_profiles: dict[str, dict[str, Any]] = {}
        self.certificates: dict[str, dict[str, Any]] = {}
        self.caches: dict[str, dict[str, Any]] = {}
        self.njs_profiles: dict[str, dict[str, Any]] = {}
        self.http_logformats: dict[str, dict[str, Any]] = {}
        self.l4_logformats: dict[str, dict[str, Any]] = {}

    def include_resolver(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("resolvers", clean_ref)
        if not rec:
            raise ValueError(f"DNS Resolver profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        self.resolvers[prof_name] = d
        return prof_name

    def include_client_auth(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("authentication", clean_ref, subtype="!server")
        if not rec:
            raise ValueError(f"Client Authentication profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        meta = rec.get("ui_meta") or {}
        if isinstance(d.get("mtls"), dict):
            cc_ref = str(meta.get("mtls_client_cert_id") or d["mtls"].get("client_certificates") or "").strip()
            if cc_ref:
                d["mtls"]["client_certificates"] = self.include_certificate(cc_ref, expected_type="certificate")
            tca_ref = str(meta.get("mtls_trusted_ca_id") or d["mtls"].get("trusted_ca_certificates") or "").strip()
            if tca_ref:
                d["mtls"]["trusted_ca_certificates"] = self.include_certificate(tca_ref, expected_type="certificate")
        self.auth_client[prof_name] = d
        return prof_name

    def include_server_auth(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("authentication", clean_ref, subtype="server")
        if not rec:
            raise ValueError(f"Server Authentication profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        meta = rec.get("ui_meta") or {}
        if isinstance(d.get("mtls"), dict):
            sc_ref = str(meta.get("srv_mtls_cert_id") or d["mtls"].get("certificate") or "").strip()
            if sc_ref:
                d["mtls"]["certificate"] = self.include_certificate(sc_ref, expected_type="certificate")
            sk_ref = str(meta.get("srv_mtls_key_id") or d["mtls"].get("key") or "").strip()
            if sk_ref:
                d["mtls"]["key"] = self.include_certificate(sk_ref, expected_type="key")
        self.auth_server[prof_name] = d
        return prof_name

    def include_authorization(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("authorization", clean_ref)
        if not rec:
            raise ValueError(f"Authorization profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        self.authorization[prof_name] = d
        return prof_name

    def include_rate_limit(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("rate_limit", clean_ref)
        if not rec:
            raise ValueError(f"Rate Limiting profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        self.rate_limits[prof_name] = d
        return prof_name

    def include_waf_policy(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("waf", clean_ref, subtype="policy")
        if not rec:
            raise ValueError(f"WAF Policy profile '{clean_ref}' was not found in Redis.")
        pol = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or pol.get("name") or clean_ref)
        pol["name"] = prof_name
        ver_auth_ids = (rec.get("ui_meta") or {}).get("version_auth_ids") or []
        for idx, ver in enumerate(pol.get("versions") or []):
            contents = ver.get("contents") or {}
            v_auth_ref = str(ver_auth_ids[idx] if idx < len(ver_auth_ids) else "").strip()
            if v_auth_ref:
                resolved_sauth = self.include_server_auth(v_auth_ref)
                if isinstance(contents, dict):
                    contents["authentication"] = [{"profile": resolved_sauth}]
            else:
                for auth_ref in contents.get("authentication") or []:
                    if auth_ref.get("profile"):
                        auth_ref["profile"] = self.include_server_auth(auth_ref["profile"])
        self.waf_policies[prof_name] = pol
        return prof_name

    def include_waf_log_profile(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("waf", clean_ref, subtype="log_profile")
        if not rec:
            raise ValueError(f"WAF Log Profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or (d.get("app_protect") or {}).get("name") or clean_ref)
        if isinstance(d.get("app_protect"), dict):
            d["app_protect"]["name"] = prof_name
        self.waf_log_profiles[prof_name] = d
        return prof_name

    def include_certificate(self, ref: str, expected_type: str | None = None) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = (
            self.store.resolve_profile("certificates", clean_ref, subtype=expected_type)
            if expected_type
            else None
        ) or self.store.resolve_profile("certificates", clean_ref)
        if not rec:
            return clean_ref
        cert = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or cert.get("name") or clean_ref)
        cert["name"] = prof_name
        meta_auth_id = str((rec.get("ui_meta") or {}).get("server_auth_id") or "").strip()
        contents = cert.get("contents") or {}
        if meta_auth_id:
            resolved_sauth = self.include_server_auth(meta_auth_id)
            if isinstance(contents, dict):
                contents["authentication"] = [{"profile": resolved_sauth}]
        else:
            for auth_ref in contents.get("authentication") or []:
                if auth_ref.get("profile"):
                    auth_ref["profile"] = self.include_server_auth(auth_ref["profile"])
        self.certificates[f"{cert.get('type', 'cert')}:{prof_name}"] = cert
        return prof_name

    def include_cache(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("cache", clean_ref)
        if not rec:
            raise ValueError(f"Cache profile '{clean_ref}' was not found in Redis.")
        d = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or d.get("name") or clean_ref)
        d["name"] = prof_name
        self.caches[prof_name] = d
        return prof_name

    def include_njs_profile(self, ref: str) -> str:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return ""
        rec = self.store.resolve_profile("njs", clean_ref)
        if not rec:
            raise ValueError(f"NGINX JavaScript (njs) profile '{clean_ref}' was not found in Redis.")
        njs_data = copy.deepcopy(rec["data"])
        prof_name = str(rec.get("name") or njs_data.get("name") or clean_ref)
        njs_data["name"] = prof_name
        if prof_name not in self.njs_profiles:
            meta_auth_id = str((rec.get("ui_meta") or {}).get("server_auth_id") or "").strip()
            file_obj = njs_data.get("file") or {}
            if meta_auth_id:
                resolved_sauth = self.include_server_auth(meta_auth_id)
                if isinstance(file_obj, dict):
                    file_obj["authentication"] = [{"profile": resolved_sauth}]
            else:
                for auth_ref in file_obj.get("authentication") or []:
                    if auth_ref.get("profile"):
                        auth_ref["profile"] = self.include_server_auth(auth_ref["profile"])
            self.njs_profiles[prof_name] = njs_data
        return prof_name.replace(" ", "_")

    def resolve_log_profile(self, ref: str, target_scope: str = "http") -> dict[str, Any] | None:
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return None
        rec = (
            self.store.resolve_profile("logging", clean_ref, subtype=target_scope)
            or self.store.resolve_profile("logging", clean_ref)
        )
        if not rec:
            raise ValueError(f"Log Profile '{clean_ref}' was not found in Redis.")
        d = rec.get("data") or {}
        log_block = copy.deepcopy(d.get("log") or {})
        lf = d.get("logformat")
        if isinstance(lf, dict) and lf.get("name") and lf.get("format"):
            if target_scope == "stream":
                self.l4_logformats[lf["name"]] = copy.deepcopy(lf)
            else:
                self.http_logformats[lf["name"]] = copy.deepcopy(lf)
        return log_block or None

    def apply_to_declaration(self, decl: dict[str, Any]) -> dict[str, Any]:
        if self.resolvers:
            decl["resolvers"] = list(self.resolvers.values())
        if self.auth_client or self.auth_server:
            auth_block: dict[str, Any] = {}
            if self.auth_client:
                auth_block["client"] = list(self.auth_client.values())
            if self.auth_server:
                auth_block["server"] = list(self.auth_server.values())
            decl["authentication"] = auth_block
        if self.authorization:
            decl["authorization"] = list(self.authorization.values())
        if self.certificates:
            decl["certificates"] = list(self.certificates.values())

        if "http" in decl and isinstance(decl["http"], dict):
            if self.rate_limits:
                decl["http"]["rate_limit"] = list(self.rate_limits.values())
            if self.waf_policies:
                decl["http"]["policies"] = list(self.waf_policies.values())
            if self.waf_log_profiles:
                decl["http"]["log_profiles"] = list(self.waf_log_profiles.values())
            if self.caches:
                decl["http"]["cache"] = list(self.caches.values())
            if self.njs_profiles:
                decl["http"]["njs_profiles"] = list(self.njs_profiles.values())
            if self.http_logformats:
                existing_http_lfs = {lf["name"]: lf for lf in (decl["http"].get("logformats") or []) if lf.get("name")}
                merged_http_lfs = {**self.http_logformats, **existing_http_lfs}
                decl["http"]["logformats"] = list(merged_http_lfs.values())

        if "layer4" in decl and isinstance(decl["layer4"], dict) and self.l4_logformats:
            existing_l4_lfs = {lf["name"]: lf for lf in (decl["layer4"].get("logformats") or []) if lf.get("name")}
            merged_l4_lfs = {**self.l4_logformats, **existing_l4_lfs}
            decl["layer4"]["logformats"] = list(merged_l4_lfs.values())
        return decl


def _build_listen_block(listen_cfg: dict[str, Any] | None, acc: _ProfileAccumulator) -> dict[str, Any] | None:
    if not listen_cfg:
        return None
    address = str(listen_cfg.get("address") or "").strip()
    http2 = bool(listen_cfg.get("http2", False))
    tls_enabled = bool(listen_cfg.get("tls_enabled", False))

    listen_obj: dict[str, Any] = {"address": address, "http2": http2}
    if tls_enabled:
        acme_issuer = str(listen_cfg.get("acme_issuer") or "").strip()
        cert = str(listen_cfg.get("certificate") or "").strip()
        key = str(listen_cfg.get("key") or "").strip()
        tls_obj: dict[str, Any] = {}
        if acme_issuer:
            tls_obj["acme_issuer"] = acme_issuer
        else:
            cert_name = acc.include_certificate(cert, expected_type="certificate")
            key_name = acc.include_certificate(key, expected_type="key")
            tls_obj["certificate"] = cert_name
            tls_obj["key"] = key_name
        ciphers = str(listen_cfg.get("ciphers") or "").strip()
        if ciphers:
            tls_obj["ciphers"] = ciphers
        protocols = [str(p).strip() for p in (listen_cfg.get("protocols") or []) if str(p).strip()]
        if protocols:
            tls_obj["protocols"] = protocols
        mtls_profile = str(listen_cfg.get("mtls_profile") or "").strip()
        if mtls_profile:
            mtls_name = acc.include_client_auth(mtls_profile)
            tls_obj["authentication"] = {"client": [{"profile": mtls_name}]}
        listen_obj["tls"] = tls_obj
    elif not address and not http2:
        return None
    return listen_obj


def _build_log_block(log_cfg: dict[str, Any] | None, default_format: str = "combined") -> dict[str, Any] | None:
    if not log_cfg:
        return None
    out: dict[str, Any] = {}
    acc_dest = str(log_cfg.get("access_destination") or "").strip()
    if acc_dest:
        acc_obj: dict[str, Any] = {
            "destination": acc_dest,
            "format": str(log_cfg.get("access_format") or default_format).strip() or default_format,
        }
        cond = str(log_cfg.get("access_condition") or "").strip()
        if cond:
            acc_obj["condition"] = cond
        out["access"] = acc_obj
    err_dest = str(log_cfg.get("error_destination") or "").strip()
    if err_dest:
        out["error"] = {
            "destination": err_dest,
            "level": str(log_cfg.get("error_level") or "info").strip() or "info",
        }
    return out or None


def _build_waf_block(waf_cfg: dict[str, Any] | None, acc: _ProfileAccumulator) -> dict[str, Any] | None:
    if not waf_cfg or not waf_cfg.get("enabled"):
        return None
    policy_ref = str(waf_cfg.get("policy") or "").strip()
    if not policy_ref:
        return None
    pol_name = acc.include_waf_policy(policy_ref)
    ap: dict[str, Any] = {"enabled": True, "policy": pol_name}
    if waf_cfg.get("log_enabled"):
        lp_ref = str(waf_cfg.get("log_profile_name") or "").strip()
        lp_name = acc.include_waf_log_profile(lp_ref) if lp_ref else ""
        ap["log"] = {
            "enabled": True,
            "profile_name": lp_name,
            "destination": str(waf_cfg.get("log_destination") or "syslog:server=127.0.0.1:514").strip(),
        }
    return ap


def _build_njs_hooks(
    hooks_in: list[dict[str, Any]] | None,
    scope: str,
    acc: _ProfileAccumulator,
) -> list[dict[str, Any]]:
    """Compile UI or declarative njs hook entries for *scope* ('http', 'server', or 'location')."""
    if not hooks_in:
        return []
    allowed_types = (
        {"js_body_filter", "js_content", "js_header_filter", "js_periodic", "js_preload_object", "js_set"}
        if scope == "location"
        else {"js_preload_object", "js_set"}
    )
    default_type = "js_content" if scope == "location" else "js_set"
    out: list[dict[str, Any]] = []
    for raw_hook in hooks_in:
        if not isinstance(raw_hook, dict):
            continue
        prof_raw = str(raw_hook.get("profile") or "").strip()
        if not prof_raw:
            continue
        mod_name = acc.include_njs_profile(prof_raw)
        fn_name = str(raw_hook.get("function") or "").strip()
        if not fn_name:
            raise ValueError(
                f"NGINX JavaScript ({scope}) hook for profile '{prof_raw}' requires an exported function name."
            )
        nested = raw_hook.get("hook") if isinstance(raw_hook.get("hook"), dict) else {}
        htype = str(raw_hook.get("type") or nested.get("type") or default_type).strip()
        if htype not in allowed_types:
            raise ValueError(
                f"NGINX JavaScript hook '{htype}' is not valid at {scope} scope (allowed: {sorted(allowed_types)})."
            )
        hook_detail: dict[str, Any] = {"type": htype}
        if htype == "js_set":
            var_raw = str(
                raw_hook.get("variable")
                if raw_hook.get("variable") is not None
                else ((nested.get("js_set") or {}).get("variable") or "")
            ).strip()
            if not var_raw:
                raise ValueError(
                    f"NGINX JavaScript js_set hook ({scope}) requires a variable name (e.g. $my_njs_var)."
                )
            if not var_raw.startswith("$"):
                var_raw = f"${var_raw}"
            hook_detail["js_set"] = {"variable": var_raw}
        elif htype == "js_preload_object":
            file_raw = str(
                raw_hook.get("preload_file")
                if raw_hook.get("preload_file") is not None
                else ((nested.get("js_preload_object") or {}).get("file") or "")
            ).strip()
            hook_detail["js_preload_object"] = {"file": file_raw}
        elif htype == "js_body_filter":
            buf_raw = str(
                raw_hook.get("buffer_type")
                if raw_hook.get("buffer_type") is not None
                else ((nested.get("js_body_filter") or {}).get("buffer_type") or "")
            ).strip()
            hook_detail["js_body_filter"] = {"buffer_type": buf_raw}
        elif htype == "js_periodic":
            intv_raw = str(
                raw_hook.get("interval")
                if raw_hook.get("interval") is not None
                else ((nested.get("js_periodic") or {}).get("interval") or "")
            ).strip()
            jit_val = (
                raw_hook.get("jitter")
                if raw_hook.get("jitter") is not None
                else ((nested.get("js_periodic") or {}).get("jitter") or 0)
            )
            aff_raw = str(
                raw_hook.get("worker_affinity")
                if raw_hook.get("worker_affinity") is not None
                else ((nested.get("js_periodic") or {}).get("worker_affinity") or "")
            ).strip()
            hook_detail["js_periodic"] = {
                "interval": intv_raw,
                "jitter": int(jit_val or 0),
                "worker_affinity": aff_raw,
            }
        out.append(
            {
                "hook": hook_detail,
                "profile": mod_name,
                "function": fn_name,
            }
        )
    return out


# ---------------------------------------------------------------------------
# 4. API Gateway Use Case -> v5.7 .declaration
# ---------------------------------------------------------------------------


def build_api_gateway_declaration(ui_state: dict[str, Any], store: RedisStore) -> dict[str, Any]:
    """Compile an API Gateway deployment state + Redis profiles into a validated v5.7 ``.declaration``."""
    acc = _ProfileAccumulator(store)

    server_name = str(ui_state.get("server_name") or "api_gateway_srv").strip()
    raw_names = ui_state.get("server_names") or []
    if isinstance(raw_names, str):
        server_names = [s.strip() for s in raw_names.split(",") if s.strip()]
    else:
        server_names = [str(s).strip() for s in raw_names if str(s).strip()]

    resolver_ref = str(ui_state.get("resolver_profile") or "").strip()
    resolver_name = acc.include_resolver(resolver_ref) if resolver_ref else ""

    # OpenAPI schema validation & encoding
    source_type = str(ui_state.get("openapi_source_type") or "inline").strip().lower()
    raw_openapi = str(ui_state.get("openapi_content") or "").strip()
    fetch_remote = bool(ui_state.get("fetch_remote", False))
    spec_check = validate_openapi_source(
        source_type=source_type,
        content=raw_openapi,
        fetch_remote=fetch_remote,
    )
    if not spec_check.get("valid"):
        errs = "; ".join(spec_check.get("errors") or ["Invalid OpenAPI schema."])
        raise ValueError(f"OpenAPI validation failed: {errs}")

    schema_sot: dict[str, Any] = {"content": spec_check["declaration_content"]}
    schema_auth = str(ui_state.get("openapi_server_auth_profile") or "").strip()
    if source_type == "url" and schema_auth:
        schema_auth_name = acc.include_server_auth(schema_auth)
        schema_sot["authentication"] = [{"profile": schema_auth_name}]

    enforcement = ui_state.get("enforcement") or {}
    agw_settings: dict[str, Any] = {
        "enabled": bool(enforcement.get("enabled", True)),
        "strip_uri": bool(enforcement.get("strip_uri", False)),
        "enforce_methods": bool(enforcement.get("enforce_methods", True)),
        "enforce_bodies": bool(enforcement.get("enforce_bodies", True)),
        "enforce_parameters": bool(enforcement.get("enforce_parameters", True)),
        "enforce_response_codes": bool(enforcement.get("enforce_response_codes", True)),
    }
    server_url = str(ui_state.get("server_url") or "").strip()
    if server_url:
        agw_settings["server_url"] = server_url

    apigw_obj: dict[str, Any] = {
        "openapi_schema": schema_sot,
        "api_gateway": agw_settings,
    }

    # Client authentication attachment (path-scoped)
    auth_cfg = ui_state.get("authentication") or {}
    client_profiles = [str(p).strip() for p in (auth_cfg.get("client_profiles") or []) if str(p).strip()]
    if client_profiles:
        resolved_cps = [acc.include_client_auth(cp) for cp in client_profiles]
        apigw_obj["authentication"] = {
            "client": [{"profile": cp} for cp in resolved_cps],
            "enforceOnPaths": bool(auth_cfg.get("enforce_on_paths", False)),
            "paths": [str(p).strip() for p in (auth_cfg.get("paths") or []) if str(p).strip()],
        }

    # Authorization rules attachment (path-scoped list)
    authz_rules_in = ui_state.get("authorization_rules") or []
    authz_out = []
    for rule in authz_rules_in:
        prof = str(rule.get("profile") or "").strip()
        if not prof:
            continue
        az_name = acc.include_authorization(prof)
        authz_out.append(
            {
                "profile": az_name,
                "enforceOnPaths": bool(rule.get("enforce_on_paths", False)),
                "paths": [str(p).strip() for p in (rule.get("paths") or []) if str(p).strip()],
            }
        )
    if authz_out:
        apigw_obj["authorization"] = authz_out

    # Rate limit rules attachment (path-scoped list)
    rl_rules_in = ui_state.get("rate_limit_rules") or []
    rl_out = []
    for rule in rl_rules_in:
        prof = str(rule.get("profile") or "").strip()
        if not prof:
            continue
        rl_name = acc.include_rate_limit(prof)
        rl_out.append(
            {
                "profile": rl_name,
                "httpcode": int(rule.get("httpcode") or 429),
                "burst": int(rule.get("burst") or 0),
                "delay": int(rule.get("delay") or 0),
                "enforceOnPaths": bool(rule.get("enforce_on_paths", False)),
                "paths": [str(p).strip() for p in (rule.get("paths") or []) if str(p).strip()],
            }
        )
    if rl_out:
        apigw_obj["rate_limit"] = rl_out

    # Cache rules attachment (optional path-scoped list)
    cache_rules_in = ui_state.get("cache_rules") or []
    cache_out = []
    for rule in cache_rules_in:
        prof = str(rule.get("profile") or "").strip()
        if not prof:
            continue
        ca_name = acc.include_cache(prof)
        cache_out.append(
            {
                "profile": ca_name,
                "key": str(rule.get("key") or "$scheme$proxy_host$request_uri").strip(),
                "enforceOnPaths": bool(rule.get("enforce_on_paths", True)),
                "paths": [str(p).strip() for p in (rule.get("paths") or []) if str(p).strip()],
            }
        )
    if cache_out:
        apigw_obj["cache"] = cache_out

    # Developer portal (Redocly, Backstage, ReadMe)
    devportal_cfg = ui_state.get("developer_portal") or {}
    if devportal_cfg.get("enabled"):
        dp_type = str(devportal_cfg.get("type") or "redocly").strip().lower()
        dp_obj: dict[str, Any] = {"enabled": True, "type": dp_type}
        if dp_type == "redocly":
            dp_obj["redocly"] = {"uri": str(devportal_cfg.get("redocly_uri") or "/devportal.html").strip()}
        elif dp_type == "backstage":
            dp_obj["backstage"] = {
                "name": str(devportal_cfg.get("backstage_name") or server_name).strip(),
                "lifecycle": str(devportal_cfg.get("backstage_lifecycle") or "production").strip(),
                "owner": str(devportal_cfg.get("backstage_owner") or "platform-team").strip(),
                "system": str(devportal_cfg.get("backstage_system") or "").strip(),
            }
        elif dp_type == "readme":
            dp_obj["readme"] = {
                "api_key": str(devportal_cfg.get("readme_api_key") or "").strip(),
                "branch": str(devportal_cfg.get("readme_branch") or "").strip(),
                "unique_id": str(devportal_cfg.get("readme_unique_id") or "").strip(),
            }
        apigw_obj["developer_portal"] = dp_obj

    # Visibility (Moesif)
    vis_cfg = ui_state.get("visibility") or {}
    if vis_cfg.get("enabled"):
        apigw_obj["visibility"] = [
            {
                "enabled": True,
                "type": "moesif",
                "moesif": {
                    "application_id": str(vis_cfg.get("moesif_application_id") or "").strip(),
                    "plugin_path": str(
                        vis_cfg.get("moesif_plugin_path") or "/usr/local/share/lua/5.1/resty/moesif"
                    ).strip(),
                },
            }
        ]

    agw_log_prof = str(ui_state.get("apigw_log_profile") or "").strip()
    agw_log = (
        acc.resolve_log_profile(agw_log_prof, target_scope="http")
        if agw_log_prof
        else _build_log_block(ui_state.get("apigw_log"))
    )
    if agw_log:
        apigw_obj["log"] = agw_log

    base_uri = str(ui_state.get("base_uri") or "/").strip() or "/"
    if not base_uri.startswith("/"):
        base_uri = f"/{base_uri}"

    loc_obj: dict[str, Any] = {
        "uri": base_uri,
        "urimatch": str(ui_state.get("urimatch") or "prefix").strip() or "prefix",
        "apigateway": apigw_obj,
    }
    loc_waf = _build_waf_block(ui_state.get("location_waf"), acc)
    if loc_waf:
        loc_obj["app_protect"] = loc_waf
    loc_njs = _build_njs_hooks(ui_state.get("location_njs"), "location", acc)
    if loc_njs:
        loc_obj["njs"] = loc_njs

    srv_obj: dict[str, Any] = {
        "name": server_name,
        "names": server_names,
        "locations": [loc_obj],
    }
    if resolver_name:
        srv_obj["resolver"] = resolver_name

    listen_obj = _build_listen_block(ui_state.get("listen"), acc)
    if listen_obj:
        srv_obj["listen"] = listen_obj

    srv_log_prof = str(ui_state.get("server_log_profile") or "").strip()
    srv_log = (
        acc.resolve_log_profile(srv_log_prof, target_scope="http")
        if srv_log_prof
        else _build_log_block(ui_state.get("server_log"))
    )
    if srv_log:
        srv_obj["log"] = srv_log

    srv_waf = _build_waf_block(ui_state.get("server_waf"), acc)
    if srv_waf:
        srv_obj["app_protect"] = srv_waf
    srv_njs = _build_njs_hooks(ui_state.get("server_njs"), "server", acc)
    if srv_njs:
        srv_obj["njs"] = srv_njs

    http_block: dict[str, Any] = {"servers": [srv_obj]}
    if resolver_name and ui_state.get("set_http_resolver", True):
        http_block["resolver"] = resolver_name
    http_njs = _build_njs_hooks(ui_state.get("http_njs"), "http", acc)
    if http_njs:
        http_block["njs"] = http_njs

    decl: dict[str, Any] = {"http": http_block}
    decl = acc.apply_to_declaration(decl)

    sem_errors = validate_declaration_semantics(decl)
    if sem_errors:
        raise DeclarationValidationError(
            "; ".join(sem_errors),
            draft_declaration=_clean_empty(decl),
        )

    try:
        validated = Declaration.model_validate(decl)
    except ValidationError as exc:
        raise DeclarationValidationError(str(exc), draft_declaration=_clean_empty(decl)) from exc
    return _clean_empty(validated.model_dump(exclude_none=True))


# ---------------------------------------------------------------------------
# 5. Reverse Proxy / Load Balancer Use Case -> v5.7 .declaration
# ---------------------------------------------------------------------------


def _normalize_upstream_ref(upstream_val: str) -> str:
    raw = (upstream_val or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith(("http://", "https://")):
        return raw
    return f"http://{raw}"


def build_reverse_proxy_declaration(ui_state: dict[str, Any], store: RedisStore) -> dict[str, Any]:
    """Compile a Reverse Proxy / Load Balancer deployment (L7 HTTP & L4 Stream) into v5.7 ``.declaration``."""
    acc = _ProfileAccumulator(store)
    decl: dict[str, Any] = {}

    # ---------------- L7 HTTP Upstreams & Servers ----------------
    http_upstreams_in = ui_state.get("http_upstreams") or []
    http_servers_in = ui_state.get("http_servers") or []

    if http_upstreams_in or http_servers_in:
        upstreams_out: list[dict[str, Any]] = []
        for u in http_upstreams_in:
            u_name = str(u.get("name") or "").strip()
            if not u_name:
                continue
            u_res_ref = str(u.get("resolver") or "").strip()
            u_res = acc.include_resolver(u_res_ref) if u_res_ref else ""
            origins_out = []
            for orig in u.get("origins") or []:
                srv_addr = str(orig.get("server") or "").strip()
                if not srv_addr:
                    continue
                origins_out.append(
                    {
                        "server": srv_addr,
                        "weight": int(orig.get("weight") or 1),
                        "max_fails": int(orig.get("max_fails") if orig.get("max_fails") is not None else 1),
                        "fail_timeout": str(orig.get("fail_timeout") or "10s").strip(),
                        "max_conns": int(orig.get("max_conns") or 0),
                        "slow_start": str(orig.get("slow_start") or "0").strip(),
                        "backup": bool(orig.get("backup", False)),
                    }
                )
            u_obj: dict[str, Any] = {"name": u_name, "origin": origins_out}
            if u_res:
                u_obj["resolver"] = u_res
            sticky_cookie = str((u.get("sticky") or {}).get("cookie") or u.get("sticky_cookie") or "").strip()
            if sticky_cookie:
                sticky_in = u.get("sticky") or {}
                u_obj["sticky"] = {
                    "cookie": sticky_cookie,
                    "expires": str(sticky_in.get("expires") or u.get("sticky_expires") or "").strip(),
                    "domain": str(sticky_in.get("domain") or u.get("sticky_domain") or "").strip(),
                    "path": str(sticky_in.get("path") or u.get("sticky_path") or "").strip(),
                }
            snippet_raw = str(u.get("snippet") or "").strip()
            if snippet_raw:
                u_obj["snippet"] = _to_sot_object(snippet_raw)
            upstreams_out.append(u_obj)

        servers_out: list[dict[str, Any]] = []
        for s in http_servers_in:
            s_name = str(s.get("name") or "").strip()
            if not s_name:
                continue
            raw_names = s.get("names") or []
            s_names = (
                [n.strip() for n in raw_names.split(",") if n.strip()]
                if isinstance(raw_names, str)
                else [str(n).strip() for n in raw_names if str(n).strip()]
            )
            s_res_ref = str(s.get("resolver") or "").strip()
            s_res = acc.include_resolver(s_res_ref) if s_res_ref else ""

            locs_out: list[dict[str, Any]] = []
            for loc in s.get("locations") or []:
                uri = str(loc.get("uri") or "/").strip() or "/"
                loc_obj: dict[str, Any] = {
                    "uri": uri,
                    "urimatch": str(loc.get("urimatch") or "prefix").strip() or "prefix",
                }
                up_ref = _normalize_upstream_ref(str(loc.get("upstream") or ""))
                if up_ref:
                    loc_obj["upstream"] = up_ref

                # Health check
                hc_in = loc.get("health_check") or {}
                if hc_in.get("enabled"):
                    loc_obj["health_check"] = {
                        "enabled": True,
                        "uri": str(hc_in.get("uri") or "/").strip() or "/",
                        "interval": int(hc_in.get("interval") or 5),
                        "fails": int(hc_in.get("fails") or 1),
                        "passes": int(hc_in.get("passes") or 1),
                    }

                # Rate limit
                rl_prof = str(loc.get("rate_limit_profile") or (loc.get("rate_limit") or {}).get("profile") or "").strip()
                if rl_prof:
                    rl_name = acc.include_rate_limit(rl_prof)
                    rl_in = loc.get("rate_limit") or {}
                    loc_obj["rate_limit"] = {
                        "profile": rl_name,
                        "httpcode": int(loc.get("rate_limit_httpcode") or rl_in.get("httpcode") or 429),
                        "burst": int(loc.get("rate_limit_burst") or rl_in.get("burst") or 0),
                        "delay": int(loc.get("rate_limit_delay") or rl_in.get("delay") or 0),
                    }

                # Client & Server Authentication
                c_auths = [str(p).strip() for p in (loc.get("client_auth_profiles") or []) if str(p).strip()]
                s_auth = str(loc.get("server_auth_profile") or "").strip()
                if c_auths or s_auth:
                    loc_auth: dict[str, Any] = {}
                    if c_auths:
                        resolved_c_auths = [acc.include_client_auth(cp) for cp in c_auths]
                        loc_auth["client"] = [{"profile": cp} for cp in resolved_c_auths]
                    if s_auth:
                        s_auth_name = acc.include_server_auth(s_auth)
                        loc_auth["server"] = [{"profile": s_auth_name}]
                    loc_obj["authentication"] = loc_auth

                # Authorization
                az_prof = str(loc.get("authorization_profile") or "").strip()
                if az_prof:
                    az_name = acc.include_authorization(az_prof)
                    loc_obj["authorization"] = {"profile": az_name}

                # Cache
                ca_prof = str(loc.get("cache_profile") or "").strip()
                if ca_prof:
                    ca_name = acc.include_cache(ca_prof)
                    loc_obj["cache"] = {
                        "profile": ca_name,
                        "key": str(loc.get("cache_key") or "$scheme$proxy_host$request_uri").strip(),
                    }

                # WAF
                loc_waf = _build_waf_block(loc.get("waf"), acc)
                if loc_waf:
                    loc_obj["app_protect"] = loc_waf

                # Headers manipulation
                hdr_in = loc.get("headers") or {}
                to_srv_set = [
                    {"name": str(h.get("name") or "").strip(), "value": str(h.get("value") or "")}
                    for h in (hdr_in.get("to_server_set") or [])
                    if str(h.get("name") or "").strip()
                ]
                to_srv_del = [str(h).strip() for h in (hdr_in.get("to_server_delete") or []) if str(h).strip()]
                to_cli_add = [
                    {"name": str(h.get("name") or "").strip(), "value": str(h.get("value") or "")}
                    for h in (hdr_in.get("to_client_add") or [])
                    if str(h.get("name") or "").strip()
                ]
                to_cli_rep = [
                    {"name": str(h.get("name") or "").strip(), "value": str(h.get("value") or "")}
                    for h in (hdr_in.get("to_client_replace") or [])
                    if str(h.get("name") or "").strip()
                ]
                to_cli_del = [str(h).strip() for h in (hdr_in.get("to_client_delete") or []) if str(h).strip()]
                headers_out: dict[str, Any] = {}
                if to_srv_set or to_srv_del:
                    headers_out["to_server"] = {"set": to_srv_set, "delete": to_srv_del}
                if to_cli_add or to_cli_rep or to_cli_del:
                    headers_out["to_client"] = {
                        "add": to_cli_add,
                        "replace": to_cli_rep,
                        "delete": to_cli_del,
                    }
                if headers_out:
                    loc_obj["headers"] = headers_out

                loc_log_prof = str(loc.get("log_profile") or "").strip()
                loc_log = (
                    acc.resolve_log_profile(loc_log_prof, target_scope="http")
                    if loc_log_prof
                    else _build_log_block(loc.get("log"))
                )
                if loc_log:
                    loc_obj["log"] = loc_log

                loc_njs = _build_njs_hooks(loc.get("njs"), "location", acc)
                if loc_njs:
                    loc_obj["njs"] = loc_njs

                locs_out.append(loc_obj)

            srv_obj: dict[str, Any] = {
                "name": s_name,
                "names": s_names,
                "locations": locs_out,
            }
            if s_res:
                srv_obj["resolver"] = s_res

            listen_obj = _build_listen_block(s.get("listen"), acc)
            if listen_obj:
                srv_obj["listen"] = listen_obj

            srv_waf = _build_waf_block(s.get("waf"), acc)
            if srv_waf:
                srv_obj["app_protect"] = srv_waf

            srv_auths = [str(p).strip() for p in (s.get("client_auth_profiles") or []) if str(p).strip()]
            if srv_auths:
                resolved_srv_auths = [acc.include_client_auth(cp) for cp in srv_auths]
                srv_obj["authentication"] = {"client": [{"profile": cp} for cp in resolved_srv_auths]}

            srv_az = str(s.get("authorization_profile") or "").strip()
            if srv_az:
                srv_az_name = acc.include_authorization(srv_az)
                srv_obj["authorization"] = {"profile": srv_az_name}

            srv_log_prof = str(s.get("log_profile") or "").strip()
            srv_log = (
                acc.resolve_log_profile(srv_log_prof, target_scope="http")
                if srv_log_prof
                else _build_log_block(s.get("log"))
            )
            if srv_log:
                srv_obj["log"] = srv_log

            srv_njs = _build_njs_hooks(s.get("njs"), "server", acc)
            if srv_njs:
                srv_obj["njs"] = srv_njs

            servers_out.append(srv_obj)

        http_block: dict[str, Any] = {}
        if upstreams_out:
            http_block["upstreams"] = upstreams_out
        if servers_out:
            http_block["servers"] = servers_out
        http_njs = _build_njs_hooks(ui_state.get("http_njs"), "http", acc)
        if http_njs:
            http_block["njs"] = http_njs
        if http_block:
            decl["http"] = http_block

    # ---------------- L4 TCP/UDP Stream Upstreams & Servers ----------------
    l4_upstreams_in = ui_state.get("layer4_upstreams") or []
    l4_servers_in = ui_state.get("layer4_servers") or []

    if l4_upstreams_in or l4_servers_in:
        l4_ups_out: list[dict[str, Any]] = []
        for u in l4_upstreams_in:
            u_name = str(u.get("name") or "").strip()
            if not u_name:
                continue
            u_res_ref = str(u.get("resolver") or "").strip()
            u_res = acc.include_resolver(u_res_ref) if u_res_ref else ""
            origins_out = []
            for orig in u.get("origins") or []:
                srv_addr = str(orig.get("server") or "").strip()
                if not srv_addr:
                    continue
                origins_out.append(
                    {
                        "server": srv_addr,
                        "weight": int(orig.get("weight") or 1),
                        "max_fails": int(orig.get("max_fails") if orig.get("max_fails") is not None else 1),
                        "fail_timeout": str(orig.get("fail_timeout") or "10s").strip(),
                        "max_conns": int(orig.get("max_conns") or 0),
                        "slow_start": str(orig.get("slow_start") or "0").strip(),
                        "backup": bool(orig.get("backup", False)),
                    }
                )
            u_obj: dict[str, Any] = {"name": u_name, "origin": origins_out}
            if u_res:
                u_obj["resolver"] = u_res
            l4_ups_out.append(u_obj)

        l4_srvs_out: list[dict[str, Any]] = []
        for s in l4_servers_in:
            s_name = str(s.get("name") or "").strip()
            if not s_name:
                continue
            s_res_ref = str(s.get("resolver") or "").strip()
            s_res = acc.include_resolver(s_res_ref) if s_res_ref else ""
            listen_in = s.get("listen") or {}
            protocol = str(listen_in.get("protocol") or "tcp").strip().lower()
            l4_listen: dict[str, Any] = {
                "address": str(listen_in.get("address") or "").strip(),
                "protocol": protocol,
            }
            if listen_in.get("tls_enabled") and protocol == "tcp":
                cert = str(listen_in.get("certificate") or "").strip()
                key = str(listen_in.get("key") or "").strip()
                cert_name = acc.include_certificate(cert, expected_type="certificate")
                key_name = acc.include_certificate(key, expected_type="key")
                l4_listen["tls"] = {"certificate": cert_name, "key": key_name}

            s_obj: dict[str, Any] = {
                "name": s_name,
                "listen": l4_listen,
                "upstream": str(s.get("upstream") or "").strip(),
            }
            if s_res:
                s_obj["resolver"] = s_res
            l4_log_prof = str(s.get("log_profile") or "").strip()
            l4_log = (
                acc.resolve_log_profile(l4_log_prof, target_scope="stream")
                if l4_log_prof
                else (
                    copy.deepcopy(s["log"])
                    if isinstance(s.get("log"), dict) and ("access" in s["log"] or "error" in s["log"])
                    else _build_log_block(s.get("log"), default_format="stream-main")
                )
            )
            if l4_log:
                s_obj["log"] = l4_log
            l4_srvs_out.append(s_obj)

        layer4_block: dict[str, Any] = {}
        if l4_ups_out:
            layer4_block["upstreams"] = l4_ups_out
        if l4_srvs_out:
            layer4_block["servers"] = l4_srvs_out
        if layer4_block:
            decl["layer4"] = layer4_block

    if not decl.get("http") and not decl.get("layer4"):
        raise ValueError("Configure at least one HTTP server/upstream or Layer 4 stream server/upstream.")

    decl = acc.apply_to_declaration(decl)

    sem_errors = validate_declaration_semantics(decl)
    if sem_errors:
        raise DeclarationValidationError(
            "; ".join(sem_errors),
            draft_declaration=_clean_empty(decl),
        )

    try:
        validated = Declaration.model_validate(decl)
    except ValidationError as exc:
        raise DeclarationValidationError(str(exc), draft_declaration=_clean_empty(decl)) from exc
    return _clean_empty(validated.model_dump(exclude_none=True))


def build_stream_declaration(ui_state: dict[str, Any], store: RedisStore) -> dict[str, Any]:
    """Compile a Layer 4 TCP/UDP Stream deployment into v5.7 ``.declaration``."""
    acc = _ProfileAccumulator(store)
    l4_upstreams_in = ui_state.get("layer4_upstreams") or ui_state.get("upstreams") or []
    l4_servers_in = ui_state.get("layer4_servers") or ui_state.get("servers") or []
    l4_logformats_in = ui_state.get("logformats") or []

    l4_ups_out: list[dict[str, Any]] = []
    l4_upstream_server_auths: dict[str, dict[str, Any]] = {}

    for u in l4_upstreams_in:
        u_name = str(u.get("name") or "").strip()
        if not u_name:
            continue
        u_res_ref = str(u.get("resolver") or "").strip()
        u_res = acc.include_resolver(u_res_ref) if u_res_ref else ""
        origins_out = []
        for orig in u.get("origins") or []:
            srv_addr = str(orig.get("server") or "").strip()
            if not srv_addr:
                continue
            origins_out.append(
                {
                    "server": srv_addr,
                    "weight": int(orig.get("weight") or 1),
                    "max_fails": int(orig.get("max_fails") if orig.get("max_fails") is not None else 1),
                    "fail_timeout": str(orig.get("fail_timeout") or "10s").strip(),
                    "max_conns": int(orig.get("max_conns") or 0),
                    "slow_start": str(orig.get("slow_start") or "0").strip(),
                    "backup": bool(orig.get("backup", False)),
                }
            )
        u_obj: dict[str, Any] = {"name": u_name, "origin": origins_out}
        if u_res:
            u_obj["resolver"] = u_res

        snip_mode = str(u.get("snippet_mode") or "none").strip().lower()
        snip_raw = str(u.get("snippet_content") if snip_mode != "url" else u.get("snippet_url") or "").strip()
        if not snip_raw and u.get("snippet"):
            snip_raw = str(u.get("snippet") or "").strip()
        if snip_mode != "none" and snip_raw:
            sauth_ref = str(u.get("snippet_server_auth") or "").strip() if snip_mode == "url" else ""
            sauth_name = ""
            if sauth_ref:
                sauth_name = acc.include_server_auth(sauth_ref)
                l4_upstream_server_auths[sauth_name] = acc.auth_server[sauth_name]
            u_obj["snippet"] = _to_sot_object(snip_raw, sauth_name)

        l4_ups_out.append(u_obj)

    l4_srvs_out: list[dict[str, Any]] = []
    for s in l4_servers_in:
        s_name = str(s.get("name") or "").strip()
        if not s_name:
            continue
        s_res_ref = str(s.get("resolver") or "").strip()
        s_res = acc.include_resolver(s_res_ref) if s_res_ref else ""
        listen_in = s.get("listen") or {}
        protocol = str(listen_in.get("protocol") or "tcp").strip().lower()
        l4_listen: dict[str, Any] = {
            "address": str(listen_in.get("address") or "").strip(),
            "protocol": protocol,
        }
        if listen_in.get("tls_enabled") and protocol == "tcp":
            cert = str(listen_in.get("certificate") or "").strip()
            key = str(listen_in.get("key") or "").strip()
            cert_name = acc.include_certificate(cert, expected_type="certificate")
            key_name = acc.include_certificate(key, expected_type="key")
            tls_obj: dict[str, Any] = {"certificate": cert_name, "key": key_name}
            ciphers = str(listen_in.get("ciphers") or "").strip()
            if ciphers:
                tls_obj["ciphers"] = ciphers
            protos = [str(p).strip() for p in (listen_in.get("protocols") or []) if str(p).strip()]
            if protos:
                tls_obj["protocols"] = protos
            mtls_prof = str(listen_in.get("mtls_profile") or "").strip()
            if mtls_prof:
                mtls_name = acc.include_client_auth(mtls_prof)
                tls_obj["authentication"] = {"client": [{"profile": mtls_name}]}
            l4_listen["tls"] = tls_obj

        s_obj: dict[str, Any] = {
            "name": s_name,
            "listen": l4_listen,
            "upstream": str(s.get("upstream") or "").strip(),
        }
        if s_res:
            s_obj["resolver"] = s_res

        s_snip_mode = str(s.get("snippet_mode") or "none").strip().lower()
        s_snip_raw = str(s.get("snippet_content") if s_snip_mode != "url" else s.get("snippet_url") or "").strip()
        if not s_snip_raw and s.get("snippet"):
            s_snip_raw = str(s.get("snippet") or "").strip()
        if s_snip_mode != "none" and s_snip_raw:
            s_auth_ref = str(s.get("snippet_server_auth") or "").strip() if s_snip_mode == "url" else ""
            s_auth_name = acc.include_server_auth(s_auth_ref) if s_auth_ref else ""
            s_obj["snippet"] = _to_sot_object(s_snip_raw, s_auth_name)

        s_log_prof = str(s.get("log_profile") or "").strip()
        s_log = (
            acc.resolve_log_profile(s_log_prof, target_scope="stream")
            if s_log_prof
            else (
                copy.deepcopy(s["log"])
                if isinstance(s.get("log"), dict) and ("access" in s["log"] or "error" in s["log"])
                else _build_log_block(s.get("log"), default_format="stream-main")
            )
        )
        if s_log:
            s_obj["log"] = s_log

        l4_srvs_out.append(s_obj)

    if not l4_ups_out and not l4_srvs_out:
        raise ValueError("Configure at least one Stream TCP/UDP server or upstream pool.")

    layer4_block: dict[str, Any] = {}
    if l4_ups_out:
        layer4_block["upstreams"] = l4_ups_out
    if l4_srvs_out:
        layer4_block["servers"] = l4_srvs_out
    if l4_upstream_server_auths:
        layer4_block["authentication"] = {"server": list(l4_upstream_server_auths.values())}

    logformats_out = []
    for lf in l4_logformats_in:
        lf_name = str(lf.get("name") or "").strip()
        lf_fmt = str(lf.get("format") or "").strip()
        if lf_name and lf_fmt:
            logformats_out.append(
                {
                    "name": lf_name,
                    "escape": str(lf.get("escape") or "default").strip(),
                    "format": lf_fmt,
                }
            )
    if logformats_out:
        layer4_block["logformats"] = logformats_out

    decl: dict[str, Any] = {"layer4": layer4_block}
    decl = acc.apply_to_declaration(decl)

    sem_errors = validate_declaration_semantics(decl)
    if sem_errors:
        raise DeclarationValidationError(
            "; ".join(sem_errors),
            draft_declaration=_clean_empty(decl),
        )

    try:
        validated = Declaration.model_validate(decl)
    except ValidationError as exc:
        raise DeclarationValidationError(str(exc), draft_declaration=_clean_empty(decl)) from exc
    return _clean_empty(validated.model_dump(exclude_none=True))


def resolve_deployment_declaration(deployment: dict[str, Any], store: RedisStore) -> dict[str, Any]:
    """Re-compile a saved deployment against current Redis profiles when ui_state is present,
    falling back to its persisted ``declaration`` snapshot if needed."""
    ui_state = deployment.get("ui_state")
    use_case = deployment.get("use_case")
    if ui_state and use_case in ("api_gateway", "reverse_proxy", "stream"):
        try:
            if use_case == "api_gateway":
                return build_api_gateway_declaration(ui_state, store)
            if use_case == "stream":
                return build_stream_declaration(ui_state, store)
            return build_reverse_proxy_declaration(ui_state, store)
        except Exception:
            # If an external URL or deleted profile prevents live recompilation, serve persisted declaration
            pass

    decl = deployment.get("declaration") or {}
    validated = Declaration.model_validate(decl)
    return _clean_empty(validated.model_dump(exclude_none=True))


def compose_full_declaration(
    output_dict: dict[str, Any],
    declaration_dict: dict[str, Any],
    license_dict: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Combine ``.output`` (with optional ``.output.license``) and ``.declaration`` into a validated v5.7 ``ConfigDeclaration`` JSON."""
    effective_output = copy.deepcopy(output_dict)
    if license_dict is not None:
        effective_output["license"] = build_and_validate_license(license_dict, strict_jwt=False)

    has_njs_profiles = bool(((declaration_dict or {}).get("http") or {}).get("njs_profiles"))
    if has_njs_profiles:
        out_type = str(effective_output.get("type") or "").strip().lower()
        target_key = "nginxone" if out_type == "nginxone" else ("nms" if out_type == "nms" else "")
        if target_key and isinstance(effective_output.get(target_key), dict):
            mods = list(effective_output[target_key].get("modules") or [])
            if "ngx_http_js_module" not in mods:
                mods.append("ngx_http_js_module")
                effective_output[target_key]["modules"] = mods

    full_payload = {
        "output": effective_output,
        "declaration": declaration_dict,
    }
    sem_errors = validate_declaration_semantics(declaration_dict)
    if sem_errors:
        raise ValueError("Declaration cross-reference errors: " + "; ".join(sem_errors))
    validated = ConfigDeclaration.model_validate(full_payload)
    return _clean_empty(validated.model_dump(exclude_none=True))
