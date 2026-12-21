"""Redis persistence layer for Output Profiles, Reusable Profiles, and Deployments."""

from __future__ import annotations

import copy
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import redis

from app.cert_inspector import get_tls_profile_expiry_status
from app.config import Settings, get_settings
from app.license_inspector import get_license_record_expiry_status

PROFILE_CATEGORIES: tuple[str, ...] = (
    "authentication",
    "authorization",
    "rate_limit",
    "resolvers",
    "waf",
    "certificates",
    "cache",
    "logging",
    "njs",
)

CORE_PROFILE_CATEGORIES: tuple[str, ...] = (
    "authentication",
    "authorization",
    "rate_limit",
    "resolvers",
    "waf",
)

DEPLOYMENT_USE_CASES: tuple[str, ...] = (
    "api_gateway",
    "reverse_proxy",
    "stream",
)

_WEBUI_UUID_NAMESPACE = uuid.UUID("a3f1e5d2-7c9b-4e8a-9d12-5b6c7d8e9f01")


def is_valid_uuid(value: str | None) -> bool:
    """Return True when *value* is a valid RFC 4122 UUID string."""
    raw = (value or "").strip()
    if not raw:
        return False
    try:
        uuid.UUID(raw)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def ensure_uuid(raw_id: str | None = None, *, namespace_tag: str = "object") -> str:
    """Return a canonical lowercase RFC 4122 UUID string.

    - Empty or None -> generates a fresh ``uuid4()``.
    - Valid UUID -> returns canonical lowercase UUID string.
    - Legacy non-UUID string -> deterministically upgrades via ``uuid5``.
    """
    raw = (raw_id or "").strip()
    if not raw:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(raw))
    except (ValueError, TypeError, AttributeError):
        return str(uuid.uuid5(_WEBUI_UUID_NAMESPACE, f"{namespace_tag}:{raw}"))


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def mask_secret_token(token: str) -> str:
    """Return a masked display representation of a Personal Access Token."""
    raw = (token or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "••••" + raw[-2:]
    return f"{raw[:4]}••••{raw[-4:]}"


def is_masked_token(token: str) -> bool:
    """Return True when *token* contains the masked placeholder ``••••``."""
    return "••••" in (token or "")


def build_entity_git_baseline(entity_kind: str, record: dict[str, Any]) -> dict[str, Any]:
    """Build a canonical semantic snapshot of *record* for GitHub change detection and resync."""
    if entity_kind == "output":
        return {
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "output": copy.deepcopy(record.get("output") or {}),
            "ui_meta": copy.deepcopy(record.get("ui_meta") or {}),
        }
    if entity_kind == "profile":
        norm_data = copy.deepcopy(record.get("data") or {})
        meta_copy = copy.deepcopy(record.get("ui_meta") or {})
        # Strip transient resolved server-auth names when UUID foreign keys are tracked in ui_meta
        meta_copy.pop("server_auth", None)
        if meta_copy.get("server_auth_id") or meta_copy.get("version_auth_ids"):
            for ver in norm_data.get("versions") or []:
                if isinstance(ver.get("contents"), dict):
                    ver["contents"].pop("authentication", None)
            if isinstance(norm_data.get("contents"), dict):
                norm_data["contents"].pop("authentication", None)
            if isinstance(norm_data.get("file"), dict):
                norm_data["file"].pop("authentication", None)
        return {
            "category": str(record.get("category") or ""),
            "subtype": str(record.get("subtype") or ""),
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "data": norm_data,
            "ui_meta": meta_copy,
        }
    if entity_kind == "deployment":
        norm_ui = {
            k: v
            for k, v in copy.deepcopy(record.get("ui_state") or {}).items()
            if k not in ("deployment_id", "deployment_name", "deployment_description")
        }
        if norm_ui:
            return {
                "name": str(record.get("name") or ""),
                "description": str(record.get("description") or ""),
                "use_case": str(record.get("use_case") or ""),
                "ui_state": norm_ui,
            }
        return {
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "use_case": str(record.get("use_case") or ""),
            "declaration": copy.deepcopy(record.get("declaration") or {}),
        }
    # composition / full composer (references Output, Deployment, and NGINX License strictly by UUID)
    return {
        "name": str(record.get("name") or ""),
        "description": str(record.get("description") or ""),
        "output_id": str(record.get("output_id") or ""),
        "deployment_id": str(record.get("deployment_id") or ""),
        "license_id": str(record.get("license_id") or ""),
        "dapi_url": str(record.get("dapi_url") or ""),
        "config_uid": str(record.get("config_uid") or ""),
    }


def _recompute_record_git_sync(
    entity_kind: str,
    record: dict[str, Any],
    existing: dict[str, Any] | None,
    explicit_git_sync: dict[str, Any] | None = None,
    github_configured: bool = False,
) -> None:
    """Attach or update ``record['git_sync']`` in-place.

    - Pulled entities edited locally are flagged ``updated=True`` when diverging from ``baseline``.
    - Newly created entities when at least one GitHub profile is configured are flagged
      ``updated=True, pending_push=True`` so the user knows they need to be pushed to Git.
    """
    if explicit_git_sync is not None:
        gs_copy = copy.deepcopy(explicit_git_sync)
        if not gs_copy.get("updated", False) and "baseline" in gs_copy:
            gs_copy["baseline"] = build_entity_git_baseline(entity_kind, record)
        record["git_sync"] = gs_copy
        return
    prev_gs = (existing or {}).get("git_sync")
    if not isinstance(prev_gs, dict):
        if existing is None and github_configured:
            now_ts = record.get("updated_at") or utc_now_iso()
            record["git_sync"] = {
                "updated": True,
                "pending_push": True,
                "created_at": now_ts,
                "modified_at": now_ts,
                "baseline": None,
            }
        return
    gs = copy.deepcopy(prev_gs)
    baseline = gs.get("baseline")
    if isinstance(baseline, dict):
        curr_snap = build_entity_git_baseline(entity_kind, record)
        is_changed = curr_snap != baseline
        gs["updated"] = is_changed
        gs.pop("pending_push", None)
        if is_changed:
            gs["modified_at"] = record.get("updated_at") or utc_now_iso()
        else:
            gs.pop("modified_at", None)
    else:
        gs["updated"] = True
        gs["pending_push"] = True
        gs["modified_at"] = record.get("updated_at") or utc_now_iso()
    record["git_sync"] = gs


class RedisStore:
    """Typed Redis repository for NGINX Declarative API v5.7 UI entities."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: redis.Redis | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._prefix = self.settings.redis_key_prefix
        self._client = client or redis.Redis(
            host=self.settings.redis_host,
            port=self.settings.redis_port,
            db=self.settings.redis_db,
            password=self.settings.redis_password,
            decode_responses=True,
            socket_connect_timeout=2.5,
            socket_timeout=2.5,
        )

    @property
    def client(self) -> redis.Redis:
        return self._client

    def _outputs_key(self) -> str:
        return f"{self._prefix}:outputs"

    def _profiles_key(self, category: str) -> str:
        if category not in PROFILE_CATEGORIES:
            raise ValueError(f"Unsupported profile category '{category}'. Valid: {PROFILE_CATEGORIES}")
        return f"{self._prefix}:profiles:{category}"

    def _deployments_key(self) -> str:
        return f"{self._prefix}:deployments"

    def _compositions_key(self) -> str:
        return f"{self._prefix}:compositions"

    def _licenses_key(self) -> str:
        return f"{self._prefix}:licenses"

    def _github_profiles_key(self) -> str:
        return f"{self._prefix}:github_profiles"

    # ------------------------------------------------------------------
    # Health & Summary
    # ------------------------------------------------------------------

    def ping(self) -> tuple[bool, float, str]:
        """Return ``(connected, latency_ms, message)``."""
        t0 = time.perf_counter()
        try:
            ok = bool(self._client.ping())
            ms = round((time.perf_counter() - t0) * 1000, 2)
            return ok, ms, f"{self.settings.redis_host}:{self.settings.redis_port}"
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000, 2)
            return False, ms, str(exc)

    def summary(self) -> dict[str, Any]:
        """Aggregate counts and Redis health for the top status bar and REST API."""
        connected, latency_ms, detail = self.ping()
        if not connected:
            return {
                "redis_connected": False,
                "redis_target": f"{self.settings.redis_host}:{self.settings.redis_port}",
                "redis_latency_ms": latency_ms,
                "redis_error": detail,
                "api_version": self.settings.api_version,
                "dapi_base_url": self.settings.dapi_base_url,
                "github_configured": False,
                "github_enabled": False,
                "counts": {
                    "outputs": 0,
                    "outputs_updated": 0,
                    "licenses": 0,
                    "licenses_expired": 0,
                    "licenses_expiring_soon": 0,
                    "profiles_total": 0,
                    "profiles_by_category": {c: 0 for c in PROFILE_CATEGORIES},
                    "profiles_updated_by_category": {c: 0 for c in PROFILE_CATEGORIES},
                    "deployments_total": 0,
                    "deployments_api_gateway": 0,
                    "deployments_reverse_proxy": 0,
                    "deployments_stream": 0,
                    "deployments_api_gateway_updated": 0,
                    "deployments_reverse_proxy_updated": 0,
                    "deployments_stream_updated": 0,
                    "compositions": 0,
                    "compositions_updated": 0,
                    "certificates_expired": 0,
                    "certificates_expiring_soon": 0,
                    "github_profiles": 0,
                    "github_profiles_enabled": 0,
                    "git_updated_total": 0,
                    "git_modified_pulled_total": 0,
                    "git_pending_push_total": 0,
                },
            }

        gh_profiles = self.list_github_profiles()
        gh_configured = len(gh_profiles) > 0
        gh_enabled_count = sum(1 for gp in gh_profiles if gp.get("enabled", True))
        gh_enabled = gh_enabled_count > 0

        def _is_git_dirty(item_rec: dict[str, Any]) -> bool:
            if not gh_configured:
                return False
            gs_rec = item_rec.get("git_sync")
            if not isinstance(gs_rec, dict) or not gs_rec.get("updated"):
                return False
            if gs_rec.get("pending_push"):
                return True
            return gh_enabled

        outputs_list = self.list_outputs()
        outputs_count = len(outputs_list)
        outputs_updated = sum(1 for o in outputs_list if _is_git_dirty(o))

        # NGINX Licenses strictly reside in Redis and are NEVER pushed to GitHub
        licenses_list = self.list_licenses()
        licenses_count = len(licenses_list)
        licenses_expired = 0
        licenses_expiring = 0
        for lic_rec in licenses_list:
            lic_info = get_license_record_expiry_status(lic_rec)
            if lic_info:
                if not lic_info.get("valid_jwt") or lic_info.get("expiry_status") == "expired":
                    licenses_expired += 1
                elif lic_info.get("expiry_status") == "expiring_soon":
                    licenses_expiring += 1

        by_cat: dict[str, int] = {}
        updated_by_cat: dict[str, int] = {}
        certs_expired = 0
        certs_expiring = 0
        all_profile_items: list[dict[str, Any]] = []
        for cat in PROFILE_CATEGORIES:
            cat_items = self.list_profiles(cat)
            all_profile_items.extend(cat_items)
            by_cat[cat] = len(cat_items)
            updated_by_cat[cat] = sum(1 for p in cat_items if _is_git_dirty(p))
            if cat == "certificates":
                for cert_rec in cat_items:
                    c_info = get_tls_profile_expiry_status(cert_rec)
                    if c_info:
                        if c_info.get("expiry_status") == "expired":
                            certs_expired += 1
                        elif c_info.get("expiry_status") == "expiring_soon":
                            certs_expiring += 1

        deployments = self.list_deployments()
        agw_count = sum(1 for d in deployments if d.get("use_case") == "api_gateway")
        rp_count = sum(1 for d in deployments if d.get("use_case") == "reverse_proxy")
        stream_count = sum(1 for d in deployments if d.get("use_case") == "stream")
        agw_updated = sum(
            1 for d in deployments if d.get("use_case") == "api_gateway" and _is_git_dirty(d)
        )
        rp_updated = sum(
            1 for d in deployments if d.get("use_case") == "reverse_proxy" and _is_git_dirty(d)
        )
        stream_updated = sum(
            1 for d in deployments if d.get("use_case") == "stream" and _is_git_dirty(d)
        )
        compositions = self.list_compositions()
        compositions_count = len(compositions)
        compositions_updated = sum(1 for c in compositions if _is_git_dirty(c))

        all_entities_flat = outputs_list + all_profile_items + deployments + compositions
        git_pending_push_total = (
            sum(
                1
                for rec in all_entities_flat
                if isinstance(rec.get("git_sync"), dict) and rec["git_sync"].get("pending_push")
            )
            if gh_configured
            else 0
        )
        git_modified_pulled_total = (
            sum(
                1
                for rec in all_entities_flat
                if isinstance(rec.get("git_sync"), dict)
                and rec["git_sync"].get("updated")
                and not rec["git_sync"].get("pending_push")
            )
            if gh_enabled
            else 0
        )
        git_updated_total = (
            outputs_updated
            + sum(updated_by_cat.values())
            + agw_updated
            + rp_updated
            + stream_updated
            + compositions_updated
        )

        return {
            "redis_connected": True,
            "redis_target": detail,
            "redis_latency_ms": latency_ms,
            "redis_error": None,
            "api_version": self.settings.api_version,
            "dapi_base_url": self.settings.dapi_base_url,
            "github_configured": gh_configured,
            "github_enabled": gh_enabled,
            "counts": {
                "outputs": outputs_count,
                "outputs_updated": outputs_updated,
                "licenses": licenses_count,
                "licenses_expired": licenses_expired,
                "licenses_expiring_soon": licenses_expiring,
                "profiles_total": sum(by_cat.values()),
                "profiles_by_category": by_cat,
                "profiles_updated_by_category": updated_by_cat,
                "deployments_total": len(deployments),
                "deployments_api_gateway": agw_count,
                "deployments_reverse_proxy": rp_count,
                "deployments_stream": stream_count,
                "deployments_api_gateway_updated": agw_updated,
                "deployments_reverse_proxy_updated": rp_updated,
                "deployments_stream_updated": stream_updated,
                "compositions": compositions_count,
                "compositions_updated": compositions_updated,
                "certificates_expired": certs_expired,
                "certificates_expiring_soon": certs_expiring,
                "github_profiles": len(gh_profiles),
                "github_profiles_enabled": gh_enabled_count,
                "git_updated_total": git_updated_total,
                "git_modified_pulled_total": git_modified_pulled_total,
                "git_pending_push_total": git_pending_push_total,
            },
        }

    # ------------------------------------------------------------------
    # Output Profiles (.output)
    # ------------------------------------------------------------------

    def list_outputs(self) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._outputs_key())
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return items

    def get_output(self, output_id: str) -> dict[str, Any] | None:
        clean_id = (output_id or "").strip()
        if not clean_id:
            return None
        raw = self._client.hget(self._outputs_key(), clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag="output")
            if alt_id != clean_id:
                raw = self._client.hget(self._outputs_key(), alt_id)
        return json.loads(raw) if raw else None

    def save_output(
        self,
        name: str,
        output_data: dict[str, Any],
        description: str = "",
        ui_meta: dict[str, Any] | None = None,
        output_id: str | None = None,
        git_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        oid = ensure_uuid(output_id, namespace_tag="output")
        existing = self.get_output(oid)
        now = utc_now_iso()
        resolved_meta = (
            dict(ui_meta)
            if ui_meta is not None
            else dict((existing or {}).get("ui_meta") or {})
        )
        record = {
            "id": oid,
            "name": name.strip() or f"output-{oid[:8]}",
            "description": description.strip(),
            "output": output_data,
            "ui_meta": resolved_meta,
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        _recompute_record_git_sync(
            "output",
            record,
            existing,
            explicit_git_sync=git_sync,
            github_configured=self.has_github_profiles(),
        )
        self._client.hset(self._outputs_key(), oid, json.dumps(record))
        return record

    def delete_output(self, output_id: str) -> bool:
        existing = self.get_output(output_id)
        oid = existing["id"] if existing else ensure_uuid(output_id, namespace_tag="output")
        return bool(self._client.hdel(self._outputs_key(), oid))

    # ------------------------------------------------------------------
    # Reusable Configuration Profiles
    # ------------------------------------------------------------------

    def list_profiles(self, category: str) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._profiles_key(category))
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: (x.get("name", "").lower(), x.get("updated_at", "")))
        return items

    def list_all_profiles(self) -> dict[str, list[dict[str, Any]]]:
        return {cat: self.list_profiles(cat) for cat in PROFILE_CATEGORIES}

    def get_profile(self, category: str, profile_id: str) -> dict[str, Any] | None:
        clean_id = (profile_id or "").strip()
        if not clean_id:
            return None
        key = self._profiles_key(category)
        raw = self._client.hget(key, clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag=f"profile:{category}")
            if alt_id != clean_id:
                raw = self._client.hget(key, alt_id)
        return json.loads(raw) if raw else None

    def find_profile_by_name(
        self,
        category: str,
        profile_name: str,
        subtype: str | None = None,
    ) -> dict[str, Any] | None:
        target = (profile_name or "").strip()
        if not target:
            return None
        for item in self.list_profiles(category):
            item_name = str(item.get("name") or "").strip()
            name_matches = item_name == target or (category == "njs" and item_name.replace(" ", "_") == target)
            if name_matches:
                if subtype is None:
                    return item
                rec_sub = str(item.get("subtype") or "").strip()
                if category == "certificates":
                    rec_ctype = str((item.get("data") or {}).get("type") or rec_sub or "certificate").strip()
                    if rec_ctype == subtype or rec_sub == subtype:
                        return item
                elif subtype == "mtls":
                    if rec_sub != "server" and str((item.get("data") or {}).get("type") or "").strip() == "mtls":
                        return item
                elif subtype == "!server":
                    if rec_sub != "server":
                        return item
                elif rec_sub == subtype:
                    return item
        return None

    def resolve_profile(
        self,
        category: str,
        ref: str,
        subtype: str | None = None,
    ) -> dict[str, Any] | None:
        """Resolve a profile reference primarily by its UUID, falling back to name for legacy inputs."""
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return None
        by_id = self.get_profile(category, clean_ref)
        if by_id is not None:
            if subtype is None:
                return by_id
            rec_sub = str(by_id.get("subtype") or "").strip()
            if category == "certificates":
                rec_ctype = str((by_id.get("data") or {}).get("type") or rec_sub or "certificate").strip()
                if rec_ctype == subtype or rec_sub == subtype:
                    return by_id
            elif subtype == "mtls":
                if rec_sub != "server" and str((by_id.get("data") or {}).get("type") or "").strip() == "mtls":
                    return by_id
            elif subtype == "!server":
                if rec_sub != "server":
                    return by_id
            elif rec_sub == subtype:
                return by_id
        return self.find_profile_by_name(category, clean_ref, subtype=subtype)

    def _normalize_profile_cross_refs(
        self,
        category: str,
        data: dict[str, Any],
        ui_meta: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Ensure profile-to-profile references in *ui_meta* use UUIDs while *data* carries resolved v5.7 names."""
        clean_data = copy.deepcopy(data or {})
        clean_meta = copy.deepcopy(ui_meta or {})
        if category == "authentication" and isinstance(clean_data.get("mtls"), dict):
            mtls_d = clean_data["mtls"]
            if "client_certificates" in mtls_d or "trusted_ca_certificates" in mtls_d:
                cc_ref = str(clean_meta.get("mtls_client_cert_id") or mtls_d.get("client_certificates") or "").strip()
                if cc_ref:
                    cc_rec = self.resolve_profile("certificates", cc_ref, subtype="certificate")
                    if cc_rec:
                        clean_meta["mtls_client_cert_id"] = cc_rec["id"]
                        mtls_d["client_certificates"] = cc_rec["name"]
                tca_ref = str(clean_meta.get("mtls_trusted_ca_id") or mtls_d.get("trusted_ca_certificates") or "").strip()
                if tca_ref:
                    tca_rec = self.resolve_profile("certificates", tca_ref, subtype="certificate")
                    if tca_rec:
                        clean_meta["mtls_trusted_ca_id"] = tca_rec["id"]
                        mtls_d["trusted_ca_certificates"] = tca_rec["name"]
            if "certificate" in mtls_d or "key" in mtls_d:
                sc_ref = str(clean_meta.get("srv_mtls_cert_id") or mtls_d.get("certificate") or "").strip()
                if sc_ref:
                    sc_rec = self.resolve_profile("certificates", sc_ref, subtype="certificate")
                    if sc_rec:
                        clean_meta["srv_mtls_cert_id"] = sc_rec["id"]
                        mtls_d["certificate"] = sc_rec["name"]
                sk_ref = str(clean_meta.get("srv_mtls_key_id") or mtls_d.get("key") or "").strip()
                if sk_ref:
                    sk_rec = self.resolve_profile("certificates", sk_ref, subtype="key")
                    if sk_rec:
                        clean_meta["srv_mtls_key_id"] = sk_rec["id"]
                        mtls_d["key"] = sk_rec["name"]

        if category in ("waf", "certificates", "njs"):
            raw_auth_ref = str(
                clean_meta.get("server_auth_id") or clean_meta.get("server_auth") or ""
            ).strip()
            # Inspect data-level authentication array if ui_meta was not populated
            if not raw_auth_ref:
                for container in (clean_data.get("contents"), clean_data.get("file")):
                    if isinstance(container, dict):
                        auth_list = container.get("authentication") or []
                        if auth_list and isinstance(auth_list[0], dict):
                            raw_auth_ref = str(auth_list[0].get("profile") or "").strip()
                            if raw_auth_ref:
                                break
            if raw_auth_ref:
                srv_rec = self.resolve_profile("authentication", raw_auth_ref, subtype="server")
                auth_uuid = srv_rec["id"] if srv_rec else ensure_uuid(raw_auth_ref, namespace_tag="profile:authentication")
                auth_name = srv_rec["name"] if srv_rec else raw_auth_ref
                clean_meta["server_auth_id"] = auth_uuid
                clean_meta.pop("server_auth", None)
                for container in (clean_data.get("contents"), clean_data.get("file")):
                    if isinstance(container, dict):
                        has_auth_list = isinstance(container.get("authentication"), list) and bool(container["authentication"])
                        is_url_sot = str(container.get("content") or container.get("url") or "").lower().startswith(
                            ("http://", "https://")
                        )
                        if has_auth_list or is_url_sot:
                            container["authentication"] = [{"profile": auth_name}]
            elif "server_auth" in clean_meta:
                clean_meta["server_auth_id"] = ""
                clean_meta.pop("server_auth", None)

            if category == "waf" and isinstance(clean_data.get("versions"), list):
                existing_ver_ids = list(clean_meta.get("version_auth_ids") or [])
                resolved_ver_ids: list[str] = []
                any_ver_auth = False
                for idx, ver in enumerate(clean_data["versions"]):
                    v_contents = ver.get("contents") if isinstance(ver, dict) else None
                    v_auth_ref = str(existing_ver_ids[idx] if idx < len(existing_ver_ids) else "").strip()
                    if not v_auth_ref and isinstance(v_contents, dict):
                        v_auth_list = v_contents.get("authentication") or []
                        if v_auth_list and isinstance(v_auth_list[0], dict):
                            v_auth_ref = str(v_auth_list[0].get("profile") or "").strip()
                    if v_auth_ref:
                        any_ver_auth = True
                        srv_rec = self.resolve_profile("authentication", v_auth_ref, subtype="server")
                        v_uuid = srv_rec["id"] if srv_rec else ensure_uuid(v_auth_ref, namespace_tag="profile:authentication")
                        v_name = srv_rec["name"] if srv_rec else v_auth_ref
                        resolved_ver_ids.append(v_uuid)
                        if isinstance(v_contents, dict) and "url" in v_contents:
                            v_contents["authentication"] = [{"profile": v_name}]
                    else:
                        resolved_ver_ids.append("")
                if any_ver_auth:
                    clean_meta["version_auth_ids"] = resolved_ver_ids
                else:
                    clean_meta.pop("version_auth_ids", None)
        return clean_data, clean_meta

    def save_profile(
        self,
        category: str,
        name: str,
        data: dict[str, Any],
        subtype: str = "",
        description: str = "",
        ui_meta: dict[str, Any] | None = None,
        profile_id: str | None = None,
        git_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = self._profiles_key(category)
        pid = ensure_uuid(profile_id, namespace_tag=f"profile:{category}")
        existing = self.get_profile(category, pid)

        # Enforce unique profile name within same (category, subtype)
        clean_name = name.strip()
        for other in self.list_profiles(category):
            if other["id"] != pid and other.get("name") == clean_name:
                if not subtype or other.get("subtype", "") == subtype:
                    raise ValueError(
                        f"A '{category}' profile named '{clean_name}' already exists (id: {other['id']})."
                    )

        now = utc_now_iso()
        raw_meta = (
            dict(ui_meta)
            if ui_meta is not None
            else dict((existing or {}).get("ui_meta") or {})
        )
        norm_data, resolved_meta = self._normalize_profile_cross_refs(category, data, raw_meta)
        record = {
            "id": pid,
            "category": category,
            "subtype": subtype,
            "name": clean_name,
            "description": description.strip(),
            "data": norm_data,
            "ui_meta": resolved_meta,
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        _recompute_record_git_sync(
            "profile",
            record,
            existing,
            explicit_git_sync=git_sync,
            github_configured=self.has_github_profiles(),
        )
        self._client.hset(key, pid, json.dumps(record))

        self._refresh_dependents_after_profile_save(category, existing, record)
        return record

    def _refresh_dependents_after_profile_save(
        self,
        category: str,
        old_rec: dict[str, Any] | None,
        new_rec: dict[str, Any],
    ) -> None:
        """Refresh compiled declaration snapshots on dependent profiles and deployments without mutating UUID keys."""
        pid = str(new_rec.get("id") or "").strip()
        old_name = str((old_rec or {}).get("name") or "").strip()
        new_name = str(new_rec.get("name") or "").strip()
        subtype = str(new_rec.get("subtype") or (old_rec or {}).get("subtype") or "").strip().lower()
        asset_type = str((new_rec.get("data") or {}).get("type") or subtype or "certificate").strip().lower()

        # If a server/SoT authentication profile was updated/renamed, refresh compiled v5.7 names in dependent profiles
        if category == "authentication" and subtype == "server" and new_name:
            for dep_cat in ("waf", "certificates", "njs"):
                for p_rec in self.list_profiles(dep_cat):
                    if _refresh_sot_auth_in_profile_record(p_rec, pid, old_name, new_name):
                        self._client.hset(self._profiles_key(dep_cat), p_rec["id"], json.dumps(p_rec))

        # Refresh compiled .declaration snapshot on any Deployment referencing this profile UUID
        probe_rec = old_rec if (old_rec and old_name and old_name != new_name) else new_rec
        matching_deps = self.find_deployments_using_profile(category, probe_rec)
        for extra_dep in self.find_deployments_using_profile(category, new_rec):
            if all(d["id"] != extra_dep["id"] for d in matching_deps):
                matching_deps.append(extra_dep)
        if not matching_deps:
            return

        from app.builder import (
            build_api_gateway_declaration,
            build_reverse_proxy_declaration,
            build_stream_declaration,
        )

        for dep in matching_deps:
            ui_s = copy.deepcopy(dep.get("ui_state") or {})
            decl = copy.deepcopy(dep.get("declaration") or {})
            changed = False

            if ui_s:
                try:
                    uc = dep.get("use_case")
                    if uc == "api_gateway":
                        new_decl = build_api_gateway_declaration(ui_s, self)
                    elif uc == "stream":
                        new_decl = build_stream_declaration(ui_s, self)
                    else:
                        new_decl = build_reverse_proxy_declaration(ui_s, self)
                    if new_decl != decl:
                        decl = new_decl
                        changed = True
                except Exception:
                    if old_name and new_name and old_name != new_name:
                        if rename_profile_in_declaration(decl, category, subtype, asset_type, old_name, new_name):
                            changed = True
            elif old_name and new_name and old_name != new_name:
                if rename_profile_in_declaration(decl, category, subtype, asset_type, old_name, new_name):
                    changed = True

            if changed:
                dep["declaration"] = decl
                self._client.hset(self._deployments_key(), dep["id"], json.dumps(dep))

    def delete_profile(self, category: str, profile_id: str) -> bool:
        existing = self.get_profile(category, profile_id)
        pid = existing["id"] if existing else ensure_uuid(profile_id, namespace_tag=f"profile:{category}")
        return bool(self._client.hdel(self._profiles_key(category), pid))

    def find_deployments_using_profile(
        self,
        category: str,
        profile_rec: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Return all saved Deployments referencing *profile_rec* via UUID (or transitive SoT/mTLS profile UUID)."""
        prof_id = str(profile_rec.get("id") or "").strip()
        prof_name = str(profile_rec.get("name") or "").strip()
        subtype = str(profile_rec.get("subtype") or "").strip().lower()

        # Collect transitive dependent profiles (e.g. server auth -> WAF/TLS/njs SoT profiles)
        transitive_profiles: list[tuple[str, dict[str, Any]]] = []
        if category == "authentication" and subtype == "server" and (prof_id or prof_name):
            for dep_cat in ("waf", "certificates", "njs"):
                for p_rec in self.list_profiles(dep_cat):
                    p_meta = p_rec.get("ui_meta") or {}
                    if (
                        (prof_id and p_meta.get("server_auth_id") == prof_id)
                        or (prof_id and prof_id in (p_meta.get("version_auth_ids") or []))
                        or (prof_name and _profile_data_references_server_auth(p_rec, prof_name))
                    ):
                        transitive_profiles.append((dep_cat, p_rec))
        elif category == "certificates" and prof_id:
            for a_rec in self.list_profiles("authentication"):
                a_meta = a_rec.get("ui_meta") or {}
                if prof_id in (
                    a_meta.get("mtls_client_cert_id"),
                    a_meta.get("mtls_trusted_ca_id"),
                    a_meta.get("srv_mtls_cert_id"),
                    a_meta.get("srv_mtls_key_id"),
                ):
                    transitive_profiles.append(("authentication", a_rec))

        matched: list[dict[str, Any]] = []
        for dep in self.list_deployments():
            if deployment_uses_profile(dep, category, profile_rec):
                matched.append(dep)
                continue
            if any(deployment_uses_profile(dep, t_cat, t_rec) for t_cat, t_rec in transitive_profiles):
                matched.append(dep)
        return matched

    # ------------------------------------------------------------------
    # Deployments (API Gateway & Reverse Proxy / Load Balancer)
    # ------------------------------------------------------------------

    def list_deployments(self, use_case: str | None = None) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._deployments_key())
        items = [json.loads(v) for v in raw_map.values()]
        if use_case:
            items = [d for d in items if d.get("use_case") == use_case]
        items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return items

    def get_deployment(self, deployment_id: str) -> dict[str, Any] | None:
        clean_id = (deployment_id or "").strip()
        if not clean_id:
            return None
        raw = self._client.hget(self._deployments_key(), clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag="deployment")
            if alt_id != clean_id:
                raw = self._client.hget(self._deployments_key(), alt_id)
        return json.loads(raw) if raw else None

    def save_deployment(
        self,
        name: str,
        use_case: str,
        declaration: dict[str, Any],
        ui_state: dict[str, Any] | None = None,
        description: str = "",
        deployment_id: str | None = None,
        git_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if use_case not in DEPLOYMENT_USE_CASES:
            raise ValueError(f"Deployment use_case must be one of {DEPLOYMENT_USE_CASES}.")
        did = ensure_uuid(deployment_id, namespace_tag="deployment")
        existing = self.get_deployment(did)
        now = utc_now_iso()
        clean_ui_state = copy.deepcopy(ui_state) if ui_state else {}
        if clean_ui_state:
            normalize_deployment_ui_state_to_uuids(clean_ui_state, self)
            clean_ui_state["deployment_id"] = did
        record = {
            "id": did,
            "name": name.strip() or f"{use_case}-{did[:8]}",
            "description": description.strip(),
            "use_case": use_case,
            "declaration": declaration,
            "ui_state": clean_ui_state,
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        _recompute_record_git_sync(
            "deployment",
            record,
            existing,
            explicit_git_sync=git_sync,
            github_configured=self.has_github_profiles(),
        )
        self._client.hset(self._deployments_key(), did, json.dumps(record))
        return record

    def delete_deployment(self, deployment_id: str) -> bool:
        existing = self.get_deployment(deployment_id)
        did = existing["id"] if existing else ensure_uuid(deployment_id, namespace_tag="deployment")
        return bool(self._client.hdel(self._deployments_key(), did))

    # ------------------------------------------------------------------
    # Saved Composers (Output UUID + Deployment UUID + License UUID)
    # ------------------------------------------------------------------

    def list_compositions(self) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._compositions_key())
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return items

    def get_composition(self, composition_id: str) -> dict[str, Any] | None:
        clean_id = (composition_id or "").strip()
        if not clean_id:
            return None
        raw = self._client.hget(self._compositions_key(), clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag="composition")
            if alt_id != clean_id:
                raw = self._client.hget(self._compositions_key(), alt_id)
        return json.loads(raw) if raw else None

    def save_composition(
        self,
        name: str,
        output_id: str,
        deployment_id: str,
        description: str = "",
        dapi_url: str = "",
        config_uid: str = "",
        license_id: str | None = None,
        license_name: str | None = None,
        composition_id: str | None = None,
        git_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Composer name is required.")
        cid = ensure_uuid(composition_id, namespace_tag="composition")
        existing = self.get_composition(cid)
        now = utc_now_iso()

        oid_raw = (output_id or "").strip()
        out_rec = self.get_output(oid_raw) if oid_raw else None
        oid_clean = out_rec["id"] if out_rec else (ensure_uuid(oid_raw, namespace_tag="output") if oid_raw else "")

        did_raw = (deployment_id or "").strip()
        dep_rec = self.get_deployment(did_raw) if did_raw else None
        did_clean = dep_rec["id"] if dep_rec else (ensure_uuid(did_raw, namespace_tag="deployment") if did_raw else "")

        lic_rec: dict[str, Any] | None = None
        missing_lic_label = ""
        if license_id is not None:
            raw_lic = license_id.strip()
            if raw_lic:
                lic_rec = self.get_license(raw_lic)
                if lic_rec is None and not is_valid_uuid(raw_lic):
                    lic_rec = self.find_license_by_name(raw_lic)
                resolved_lic_id = lic_rec["id"] if lic_rec else ensure_uuid(raw_lic, namespace_tag="license")
                missing_lic_label = raw_lic
            else:
                resolved_lic_id = ""
        elif license_name is not None:
            raw_lic_name = license_name.strip()
            if raw_lic_name:
                lic_rec = self.find_license_by_name(raw_lic_name) or self.get_license(raw_lic_name)
                resolved_lic_id = lic_rec["id"] if lic_rec else ensure_uuid(raw_lic_name, namespace_tag="license")
                missing_lic_label = raw_lic_name
            else:
                resolved_lic_id = ""
        else:
            resolved_lic_id = str((existing or {}).get("license_id") or "").strip()
            if resolved_lic_id:
                lic_rec = self.get_license(resolved_lic_id)
                missing_lic_label = resolved_lic_id

        if resolved_lic_id and lic_rec is None and git_sync is None:
            raise ValueError(f"NGINX License '{missing_lic_label or resolved_lic_id}' not found in Redis.")

        record = {
            "id": cid,
            "name": clean_name,
            "description": description.strip(),
            "output_id": oid_clean,
            "deployment_id": did_clean,
            "license_id": resolved_lic_id,
            "dapi_url": dapi_url.strip(),
            "config_uid": config_uid.strip(),
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        _recompute_record_git_sync(
            "composition",
            record,
            existing,
            explicit_git_sync=git_sync,
            github_configured=self.has_github_profiles(),
        )
        self._client.hset(self._compositions_key(), cid, json.dumps(record))
        return record

    def delete_composition(self, composition_id: str) -> bool:
        existing = self.get_composition(composition_id)
        cid = existing["id"] if existing else ensure_uuid(composition_id, namespace_tag="composition")
        return bool(self._client.hdel(self._compositions_key(), cid))

    # ------------------------------------------------------------------
    # NGINX Licenses (.output.license — Strictly Redis-Only, Never GitHub)
    # ------------------------------------------------------------------

    def list_licenses(self) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._licenses_key())
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: (x.get("name", "").lower(), x.get("updated_at", "")))
        return items

    def get_license(self, license_id: str) -> dict[str, Any] | None:
        clean_id = (license_id or "").strip()
        if not clean_id:
            return None
        raw = self._client.hget(self._licenses_key(), clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag="license")
            if alt_id != clean_id:
                raw = self._client.hget(self._licenses_key(), alt_id)
        return json.loads(raw) if raw else None

    def find_license_by_name(self, license_name: str) -> dict[str, Any] | None:
        target = (license_name or "").strip()
        if not target:
            return None
        for item in self.list_licenses():
            if item.get("name") == target:
                return item
        return None

    def resolve_license(self, ref: str) -> dict[str, Any] | None:
        """Resolve an NGINX License reference by UUID first, falling back to name."""
        clean_ref = (ref or "").strip()
        if not clean_ref:
            return None
        return self.get_license(clean_ref) or self.find_license_by_name(clean_ref)

    def save_license(
        self,
        name: str,
        data: dict[str, Any],
        description: str = "",
        license_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist an NGINX Plus license entry strictly in local Redis (never flagged or pushed to GitHub)."""
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("License name is required.")
        lid = ensure_uuid(license_id, namespace_tag="license")
        existing = self.get_license(lid)

        for other in self.list_licenses():
            if other["id"] != lid and other.get("name") == clean_name:
                raise ValueError(
                    f"An NGINX License named '{clean_name}' already exists (id: {other['id']})."
                )

        now = utc_now_iso()
        record = {
            "id": lid,
            "name": clean_name,
            "description": (description or "").strip(),
            "data": data,
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self._client.hset(self._licenses_key(), lid, json.dumps(record))
        return record

    def delete_license(self, license_id: str) -> bool:
        existing = self.get_license(license_id)
        lid = existing["id"] if existing else ensure_uuid(license_id, namespace_tag="license")
        return bool(self._client.hdel(self._licenses_key(), lid))

    # ------------------------------------------------------------------
    # Source of Truth: GitHub Repository Profiles
    # ------------------------------------------------------------------

    @staticmethod
    def _sanitize_github_record(rec: dict[str, Any], mask_secrets: bool) -> dict[str, Any]:
        out = copy.deepcopy(rec)
        raw_pat = str(out.get("pat") or "")
        out["has_pat"] = bool(raw_pat)
        out["pat_masked"] = mask_secret_token(raw_pat)
        if mask_secrets:
            out["pat"] = out["pat_masked"]
        return out

    def list_github_profiles(self, mask_secrets: bool = False) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._github_profiles_key())
        items = [self._sanitize_github_record(json.loads(v), mask_secrets) for v in raw_map.values()]
        items.sort(key=lambda x: (x.get("name", "").lower(), x.get("updated_at", "")))
        return items

    def get_github_profile(self, profile_id: str, mask_secrets: bool = False) -> dict[str, Any] | None:
        clean_id = (profile_id or "").strip()
        if not clean_id:
            return None
        raw = self._client.hget(self._github_profiles_key(), clean_id)
        if not raw:
            alt_id = ensure_uuid(clean_id, namespace_tag="github_profile")
            if alt_id != clean_id:
                raw = self._client.hget(self._github_profiles_key(), alt_id)
        if not raw:
            return None
        return self._sanitize_github_record(json.loads(raw), mask_secrets)

    def has_github_profiles(self) -> bool:
        """Return True when at least one GitHub Source-of-Truth profile is configured in Redis."""
        return bool(self._client.hlen(self._github_profiles_key()))

    def is_github_enabled(self) -> bool:
        """Return True when at least one saved GitHub profile has ``enabled == True``."""
        return any(bool(gp.get("enabled", True)) for gp in self.list_github_profiles())

    def save_github_profile(
        self,
        name: str,
        organization: str,
        repository: str,
        pat: str = "",
        branch: str = "main",
        base_path: str = "",
        enabled: bool = True,
        description: str = "",
        api_base_url: str = "https://api.github.com",
        profile_id: str | None = None,
        mask_secrets: bool = False,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("GitHub profile name is required.")
        clean_org = (organization or "").strip().strip("/")
        for gh_prefix in ("https://github.com/", "http://github.com/", "github.com/"):
            if clean_org.lower().startswith(gh_prefix):
                clean_org = clean_org[len(gh_prefix) :].strip("/")
        clean_repo = (repository or "").strip().strip("/")
        for gh_prefix in ("https://github.com/", "http://github.com/", "github.com/"):
            if clean_repo.lower().startswith(gh_prefix):
                clean_repo = clean_repo[len(gh_prefix) :].strip("/")
        if "/" in clean_repo and clean_org and clean_repo.lower().startswith(f"{clean_org.lower()}/"):
            clean_repo = clean_repo[len(clean_org) + 1 :].strip("/")
        if clean_repo.endswith(".git"):
            clean_repo = clean_repo[:-4]
        gid = ensure_uuid(profile_id, namespace_tag="github_profile")
        existing = self.get_github_profile(gid, mask_secrets=False)

        for other in self.list_github_profiles(mask_secrets=False):
            if other["id"] != gid and str(other.get("name") or "").strip().lower() == clean_name.lower():
                raise ValueError(f"A GitHub profile named '{clean_name}' already exists.")

        raw_pat_in = (pat or "").strip()
        if existing and (not raw_pat_in or is_masked_token(raw_pat_in)):
            resolved_pat = str(existing.get("pat") or "")
        else:
            resolved_pat = raw_pat_in

        if enabled:
            if not clean_org:
                raise ValueError("GitHub organization / owner name is required when GitHub support is enabled.")
            if not clean_repo:
                raise ValueError("GitHub repository name is required when GitHub support is enabled.")
            if not resolved_pat or is_masked_token(resolved_pat):
                raise ValueError("GitHub Personal Access Token (PAT) is required when GitHub support is enabled.")

        clean_branch = (branch or "").strip().strip("/")
        if clean_branch.startswith("refs/heads/"):
            clean_branch = clean_branch[len("refs/heads/") :]
        elif clean_branch.startswith("heads/"):
            clean_branch = clean_branch[len("heads/") :]
        clean_branch = clean_branch or "main"
        clean_base_path = "/".join(seg for seg in (base_path or "").strip().replace("\\", "/").split("/") if seg)
        clean_api_url = (api_base_url or "https://api.github.com").strip().rstrip("/")
        now = utc_now_iso()
        record = {
            "id": gid,
            "name": clean_name,
            "description": (description or "").strip(),
            "enabled": bool(enabled),
            "organization": clean_org,
            "repository": clean_repo,
            "branch": clean_branch,
            "base_path": clean_base_path,
            "pat": resolved_pat,
            "api_base_url": clean_api_url,
            "last_pull_at": (existing or {}).get("last_pull_at"),
            "last_push_at": (existing or {}).get("last_push_at"),
            "last_commit_sha": (existing or {}).get("last_commit_sha") or "",
            "last_sync_summary": (existing or {}).get("last_sync_summary") or "",
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self._client.hset(self._github_profiles_key(), gid, json.dumps(record))
        return self._sanitize_github_record(record, mask_secrets=mask_secrets)

    def update_github_profile_sync_meta(
        self,
        profile_id: str,
        *,
        last_pull_at: str | None = None,
        last_push_at: str | None = None,
        last_commit_sha: str | None = None,
        last_sync_summary: str | None = None,
        branch: str | None = None,
    ) -> dict[str, Any] | None:
        rec = self.get_github_profile(profile_id, mask_secrets=False)
        if not rec:
            return None
        if last_pull_at is not None:
            rec["last_pull_at"] = last_pull_at
        if last_push_at is not None:
            rec["last_push_at"] = last_push_at
        if last_commit_sha is not None:
            rec["last_commit_sha"] = last_commit_sha
        if last_sync_summary is not None:
            rec["last_sync_summary"] = last_sync_summary
        if branch is not None and branch.strip():
            rec["branch"] = branch.strip()
        rec["updated_at"] = utc_now_iso()
        self._client.hset(self._github_profiles_key(), rec["id"], json.dumps(rec))
        return rec

    def delete_github_profile(self, profile_id: str) -> bool:
        existing = self.get_github_profile(profile_id, mask_secrets=False)
        gid = existing["id"] if existing else ensure_uuid(profile_id, namespace_tag="github_profile")
        return bool(self._client.hdel(self._github_profiles_key(), gid))


def resolve_output_submission_timeout(out_rec: dict[str, Any] | None, default: float = 120.0) -> float:
    """Return the UI-internal submission timeout (seconds) configured on an Output Profile record."""
    if not out_rec:
        return default
    ui_meta = out_rec.get("ui_meta") or {}
    out_type = str((out_rec.get("output") or {}).get("type") or "nms").strip().lower()
    raw_val = (
        ui_meta.get("nginxone_timeout")
        if out_type == "nginxone"
        else ui_meta.get("nms_timeout")
    )
    if raw_val is None:
        raw_val = ui_meta.get("submission_timeout", default)
    try:
        parsed = float(raw_val)
    except (TypeError, ValueError):
        return default
    return max(1.0, parsed)


def normalize_deployment_ui_state_to_uuids(ui_s: dict[str, Any], store: RedisStore) -> dict[str, Any]:
    """Normalize every profile reference in *ui_s* in-place to the referenced profile's canonical UUID."""
    if not ui_s:
        return ui_s

    def _norm(category: str, val: Any, subtype: str | None = None) -> str:
        raw = str(val or "").strip()
        if not raw:
            return ""
        rec = store.resolve_profile(category, raw, subtype=subtype)
        if rec:
            return str(rec["id"])
        return raw

    def _norm_list(category: str, items: Any, subtype: str | None = None) -> list[str]:
        if not isinstance(items, list):
            return []
        return [_norm(category, it, subtype=subtype) for it in items if str(it or "").strip()]

    http_servers = ui_s.get("http_servers") or []
    l4_servers = (ui_s.get("layer4_servers") or []) + (ui_s.get("servers") or [])
    l4_upstreams = (ui_s.get("layer4_upstreams") or []) + (ui_s.get("upstreams") or [])

    # Resolvers
    if ui_s.get("resolver_profile"):
        ui_s["resolver_profile"] = _norm("resolvers", ui_s.get("resolver_profile"))
    for u in (ui_s.get("http_upstreams") or []) + l4_upstreams:
        if isinstance(u, dict) and u.get("resolver"):
            u["resolver"] = _norm("resolvers", u.get("resolver"))
    for s in http_servers + l4_servers:
        if isinstance(s, dict) and s.get("resolver"):
            s["resolver"] = _norm("resolvers", s.get("resolver"))

    # Server Authentication
    if ui_s.get("openapi_server_auth_profile"):
        ui_s["openapi_server_auth_profile"] = _norm(
            "authentication", ui_s.get("openapi_server_auth_profile"), subtype="server"
        )
    for s in http_servers:
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and loc.get("server_auth_profile"):
                loc["server_auth_profile"] = _norm(
                    "authentication", loc.get("server_auth_profile"), subtype="server"
                )
    for it in l4_upstreams + l4_servers:
        if isinstance(it, dict) and it.get("snippet_server_auth"):
            it["snippet_server_auth"] = _norm(
                "authentication", it.get("snippet_server_auth"), subtype="server"
            )

    # Client Authentication & Listener TLS / mTLS
    auth_top = ui_s.get("authentication")
    if isinstance(auth_top, dict) and "client_profiles" in auth_top:
        auth_top["client_profiles"] = _norm_list("authentication", auth_top.get("client_profiles"), subtype="!server")
    for s in http_servers:
        if isinstance(s, dict) and "client_auth_profiles" in s:
            s["client_auth_profiles"] = _norm_list("authentication", s.get("client_auth_profiles"), subtype="!server")
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and "client_auth_profiles" in loc:
                loc["client_auth_profiles"] = _norm_list(
                    "authentication", loc.get("client_auth_profiles"), subtype="!server"
                )

    for lb in [
        ui_s.get("listen"),
        *(s.get("listen") for s in http_servers if isinstance(s, dict)),
        *(ls.get("listen") for ls in l4_servers if isinstance(ls, dict)),
    ]:
        if isinstance(lb, dict):
            if lb.get("certificate"):
                lb["certificate"] = _norm("certificates", lb.get("certificate"), subtype="certificate")
            if lb.get("key"):
                lb["key"] = _norm("certificates", lb.get("key"), subtype="key")
            if lb.get("mtls_profile"):
                lb["mtls_profile"] = _norm("authentication", lb.get("mtls_profile"), subtype="mtls")

    # Authorization
    for r in ui_s.get("authorization_rules") or []:
        if isinstance(r, dict) and r.get("profile"):
            r["profile"] = _norm("authorization", r.get("profile"))
    for s in http_servers:
        if isinstance(s, dict) and s.get("authorization_profile"):
            s["authorization_profile"] = _norm("authorization", s.get("authorization_profile"))
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and loc.get("authorization_profile"):
                loc["authorization_profile"] = _norm("authorization", loc.get("authorization_profile"))

    # Rate Limit
    for r in ui_s.get("rate_limit_rules") or []:
        if isinstance(r, dict) and r.get("profile"):
            r["profile"] = _norm("rate_limit", r.get("profile"))
    for s in http_servers:
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and loc.get("rate_limit_profile"):
                loc["rate_limit_profile"] = _norm("rate_limit", loc.get("rate_limit_profile"))

    # WAF Policies & WAF Log Profiles
    for w in [
        ui_s.get("server_waf"),
        ui_s.get("location_waf"),
        *(s.get("waf") for s in http_servers if isinstance(s, dict)),
        *(loc.get("waf") for s in http_servers for loc in (s.get("locations") or []) if isinstance(loc, dict)),
    ]:
        if isinstance(w, dict):
            if w.get("policy"):
                w["policy"] = _norm("waf", w.get("policy"), subtype="policy")
            if w.get("log_profile_name"):
                w["log_profile_name"] = _norm("waf", w.get("log_profile_name"), subtype="log_profile")

    # Cache
    for r in ui_s.get("cache_rules") or []:
        if isinstance(r, dict) and r.get("profile"):
            r["profile"] = _norm("cache", r.get("profile"))
    for s in http_servers:
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and loc.get("cache_profile"):
                loc["cache_profile"] = _norm("cache", loc.get("cache_profile"))

    # Logging
    for fk in ("server_log_profile", "apigw_log_profile"):
        if ui_s.get(fk):
            ui_s[fk] = _norm("logging", ui_s.get(fk), subtype="http")
    for s in http_servers:
        if isinstance(s, dict) and s.get("log_profile"):
            s["log_profile"] = _norm("logging", s.get("log_profile"), subtype="http")
        for loc in s.get("locations") or []:
            if isinstance(loc, dict) and loc.get("log_profile"):
                loc["log_profile"] = _norm("logging", loc.get("log_profile"), subtype="http")
    for ls in l4_servers:
        if isinstance(ls, dict) and ls.get("log_profile"):
            ls["log_profile"] = _norm("logging", ls.get("log_profile"), subtype="stream")

    # NGINX JavaScript (njs)
    for hl in [
        ui_s.get("http_njs"),
        ui_s.get("server_njs"),
        ui_s.get("location_njs"),
        *(s.get("njs") for s in http_servers if isinstance(s, dict)),
        *(loc.get("njs") for s in http_servers for loc in (s.get("locations") or []) if isinstance(loc, dict)),
    ]:
        for h in hl or []:
            if isinstance(h, dict) and h.get("profile"):
                h["profile"] = _norm("njs", h.get("profile"))

    return ui_s


def deployment_uses_profile(
    dep: dict[str, Any],
    category: str,
    profile_rec: dict[str, Any],
) -> bool:
    """Return True if *dep* references *profile_rec* by UUID in UI state (or by name when UI state is absent)."""
    prof_id = str(profile_rec.get("id") or "").strip()
    prof_name = str(profile_rec.get("name") or "").strip()
    tokens = {t for t in (prof_id, prof_name) if t}
    if not tokens:
        return False
    subtype = str(profile_rec.get("subtype") or "").strip().lower()
    data = profile_rec.get("data") or {}
    ui_s = dep.get("ui_state") or {}
    has_ui_s = bool(ui_s)
    decl = dep.get("declaration") or {}
    http_d = decl.get("http") or {}
    l4_d = decl.get("layer4") or {}
    http_servers = ui_s.get("http_servers") or []
    l4_servers = ui_s.get("layer4_servers") or ui_s.get("servers") or []
    l4_upstreams = ui_s.get("layer4_upstreams") or ui_s.get("upstreams") or []

    if category == "resolvers":
        if ui_s.get("resolver_profile") in tokens:
            return True
        if any(u.get("resolver") in tokens for u in (ui_s.get("http_upstreams") or []) + l4_upstreams):
            return True
        if any(s.get("resolver") in tokens for s in http_servers + l4_servers):
            return True
        if not has_ui_s and prof_name:
            if http_d.get("resolver") == prof_name:
                return True
            return any(r.get("name") == prof_name for r in (decl.get("resolvers") or []))
        return False

    if category == "authentication":
        if subtype == "server":
            if ui_s.get("openapi_source_type") == "url" and ui_s.get("openapi_server_auth_profile") in tokens:
                return True
            if any(
                loc.get("server_auth_profile") in tokens
                for s in http_servers
                for loc in (s.get("locations") or [])
            ):
                return True
            if any(
                it.get("snippet_mode") == "url" and it.get("snippet_server_auth") in tokens
                for it in l4_upstreams + l4_servers
            ):
                return True
            if not has_ui_s and prof_name:
                srv_auths = ((decl.get("authentication") or {}).get("server") or []) + (
                    ((l4_d.get("authentication") or {}).get("server") or [])
                )
                return any(a.get("name") == prof_name for a in srv_auths)
            return False

        # Client authentication (JWT, mTLS, OIDC)
        if any(v in tokens for v in ((ui_s.get("authentication") or {}).get("client_profiles") or [])):
            return True
        listen_top = ui_s.get("listen") or {}
        if listen_top.get("tls_enabled") and listen_top.get("mtls_profile") in tokens:
            return True
        for s in http_servers:
            if any(v in tokens for v in (s.get("client_auth_profiles") or [])):
                return True
            sl = s.get("listen") or {}
            if sl.get("tls_enabled") and sl.get("mtls_profile") in tokens:
                return True
            for loc in s.get("locations") or []:
                if any(v in tokens for v in (loc.get("client_auth_profiles") or [])):
                    return True
        for ls in l4_servers:
            ll = ls.get("listen") or {}
            if ll.get("tls_enabled") and ll.get("mtls_profile") in tokens:
                return True
        if not has_ui_s and prof_name:
            return any(a.get("name") == prof_name for a in ((decl.get("authentication") or {}).get("client") or []))
        return False

    if category == "authorization":
        if any(r.get("profile") in tokens for r in (ui_s.get("authorization_rules") or [])):
            return True
        for s in http_servers:
            if s.get("authorization_profile") in tokens:
                return True
            if any(loc.get("authorization_profile") in tokens for loc in (s.get("locations") or [])):
                return True
        if not has_ui_s and prof_name:
            return any(a.get("name") == prof_name for a in (decl.get("authorization") or []))
        return False

    if category == "rate_limit":
        if any(r.get("profile") in tokens for r in (ui_s.get("rate_limit_rules") or [])):
            return True
        if any(
            loc.get("rate_limit_profile") in tokens
            for s in http_servers
            for loc in (s.get("locations") or [])
        ):
            return True
        if not has_ui_s and prof_name:
            return any(r.get("name") == prof_name for r in (http_d.get("rate_limit") or []))
        return False

    if category == "waf":
        waf_blocks = [
            ui_s.get("server_waf"),
            ui_s.get("location_waf"),
            *(s.get("waf") for s in http_servers),
            *(loc.get("waf") for s in http_servers for loc in (s.get("locations") or [])),
        ]
        if subtype == "log_profile":
            if any(
                isinstance(w, dict)
                and w.get("enabled")
                and w.get("log_enabled")
                and w.get("log_profile_name") in tokens
                for w in waf_blocks
            ):
                return True
            if not has_ui_s and prof_name:
                return any(
                    (lp.get("app_protect") or {}).get("name") == prof_name
                    for lp in (http_d.get("log_profiles") or [])
                )
            return False
        if any(isinstance(w, dict) and w.get("enabled") and w.get("policy") in tokens for w in waf_blocks):
            return True
        if not has_ui_s and prof_name:
            return any(p.get("name") == prof_name for p in (http_d.get("policies") or []))
        return False

    if category == "certificates":
        asset_type = str(data.get("type") or subtype or "certificate").strip().lower()
        field_key = "key" if asset_type == "key" else "certificate"
        listen_top = ui_s.get("listen") or {}
        if listen_top.get("tls_enabled") and listen_top.get(field_key) in tokens:
            return True
        for s in http_servers:
            sl = s.get("listen") or {}
            if sl.get("tls_enabled") and sl.get(field_key) in tokens:
                return True
        for ls in l4_servers:
            ll = ls.get("listen") or {}
            if ll.get("tls_enabled") and ll.get("protocol", "tcp") == "tcp" and ll.get(field_key) in tokens:
                return True
        if not has_ui_s and prof_name:
            return any(
                c.get("name") == prof_name and str(c.get("type") or asset_type).lower() == asset_type
                for c in (decl.get("certificates") or [])
            )
        return False

    if category == "cache":
        if any(r.get("profile") in tokens for r in (ui_s.get("cache_rules") or [])):
            return True
        if any(
            loc.get("cache_profile") in tokens
            for s in http_servers
            for loc in (s.get("locations") or [])
        ):
            return True
        if not has_ui_s and prof_name:
            return any(c.get("name") == prof_name for c in (http_d.get("cache") or []))
        return False

    if category == "logging":
        if subtype == "stream":
            return any(ls.get("log_profile") in tokens for ls in l4_servers)
        if ui_s.get("server_log_profile") in tokens or ui_s.get("apigw_log_profile") in tokens:
            return True
        for s in http_servers:
            if s.get("log_profile") in tokens:
                return True
            if any(loc.get("log_profile") in tokens for loc in (s.get("locations") or [])):
                return True
        return False

    if category == "njs":
        njs_tokens = set(tokens)
        if prof_name:
            njs_tokens.add(prof_name.replace(" ", "_"))
        hook_lists = [
            ui_s.get("http_njs") or [],
            ui_s.get("server_njs") or [],
            ui_s.get("location_njs") or [],
            *(s.get("njs") or [] for s in http_servers),
            *(loc.get("njs") or [] for s in http_servers for loc in (s.get("locations") or [])),
        ]
        if any(
            isinstance(h, dict) and str(h.get("profile") or "").strip() in njs_tokens
            for hl in hook_lists
            for h in hl
        ):
            return True
        if not has_ui_s and prof_name:
            return any(
                str(p.get("name") or "").strip() in njs_tokens
                for p in (http_d.get("njs_profiles") or [])
            )
        return False

    return False


def _profile_data_references_server_auth(rec: dict[str, Any], auth_name: str) -> bool:
    if not auth_name:
        return False
    d = rec.get("data") or {}
    for ver in d.get("versions") or []:
        if any(ar.get("profile") == auth_name for ar in ((ver.get("contents") or {}).get("authentication") or [])):
            return True
    for container in (d.get("contents"), d.get("file")):
        if isinstance(container, dict):
            if any(ar.get("profile") == auth_name for ar in (container.get("authentication") or [])):
                return True
    return False


def _refresh_sot_auth_in_profile_record(
    rec: dict[str, Any],
    auth_uuid: str,
    old_name: str,
    new_name: str,
) -> bool:
    changed = False
    d = rec.get("data") or {}
    meta = rec.get("ui_meta") or {}
    has_uuid_match = bool(auth_uuid and meta.get("server_auth_id") == auth_uuid)
    ver_auth_ids = meta.get("version_auth_ids") or []

    for idx, ver in enumerate(d.get("versions") or []):
        ver_contents = ver.get("contents")
        if not isinstance(ver_contents, dict):
            continue
        ver_match = bool(auth_uuid and idx < len(ver_auth_ids) and ver_auth_ids[idx] == auth_uuid)
        if ver_match and "url" in ver_contents:
            desired = [{"profile": new_name}]
            if ver_contents.get("authentication") != desired:
                ver_contents["authentication"] = desired
                changed = True
        else:
            for ar in ver_contents.get("authentication") or []:
                if old_name and ar.get("profile") == old_name:
                    ar["profile"] = new_name
                    changed = True

    for container in (d.get("contents"), d.get("file")):
        if not isinstance(container, dict):
            continue
        if has_uuid_match and "url" in container:
            desired = [{"profile": new_name}]
            if container.get("authentication") != desired:
                container["authentication"] = desired
                changed = True
        else:
            for ar in container.get("authentication") or []:
                if old_name and ar.get("profile") == old_name:
                    ar["profile"] = new_name
                    changed = True
    return changed


def rename_profile_in_ui_state(
    ui_s: dict[str, Any],
    category: str,
    subtype: str,
    asset_type: str,
    old_name: str,
    new_name: str,
) -> bool:
    """Mutate *ui_s* in-place, replacing references to *old_name* with *new_name*. Returns True if modified."""
    if not ui_s or not old_name or not new_name or old_name == new_name:
        return False
    changed = False
    sub = (subtype or "").strip().lower()
    http_servers = ui_s.get("http_servers") or []
    l4_servers = (ui_s.get("layer4_servers") or []) + (ui_s.get("servers") or [])
    l4_upstreams = (ui_s.get("layer4_upstreams") or []) + (ui_s.get("upstreams") or [])

    def _replace_list_items(lst: list[Any]) -> bool:
        hit = False
        for i, v in enumerate(lst):
            if v == old_name:
                lst[i] = new_name
                hit = True
        return hit

    if category == "resolvers":
        if ui_s.get("resolver_profile") == old_name:
            ui_s["resolver_profile"] = new_name
            changed = True
        for u in (ui_s.get("http_upstreams") or []) + l4_upstreams:
            if u.get("resolver") == old_name:
                u["resolver"] = new_name
                changed = True
        for s in http_servers + l4_servers:
            if s.get("resolver") == old_name:
                s["resolver"] = new_name
                changed = True

    elif category == "authentication":
        if sub == "server":
            if ui_s.get("openapi_server_auth_profile") == old_name:
                ui_s["openapi_server_auth_profile"] = new_name
                changed = True
            for s in http_servers:
                for loc in s.get("locations") or []:
                    if loc.get("server_auth_profile") == old_name:
                        loc["server_auth_profile"] = new_name
                        changed = True
            for it in l4_upstreams + l4_servers:
                if it.get("snippet_server_auth") == old_name:
                    it["snippet_server_auth"] = new_name
                    changed = True
        else:
            auth_top = ui_s.get("authentication")
            if isinstance(auth_top, dict) and isinstance(auth_top.get("client_profiles"), list):
                if _replace_list_items(auth_top["client_profiles"]):
                    changed = True
            listen_top = ui_s.get("listen")
            if isinstance(listen_top, dict) and listen_top.get("mtls_profile") == old_name:
                listen_top["mtls_profile"] = new_name
                changed = True
            for s in http_servers:
                if isinstance(s.get("client_auth_profiles"), list) and _replace_list_items(s["client_auth_profiles"]):
                    changed = True
                sl = s.get("listen")
                if isinstance(sl, dict) and sl.get("mtls_profile") == old_name:
                    sl["mtls_profile"] = new_name
                    changed = True
                for loc in s.get("locations") or []:
                    if isinstance(loc.get("client_auth_profiles"), list) and _replace_list_items(loc["client_auth_profiles"]):
                        changed = True
            for ls in l4_servers:
                ll = ls.get("listen")
                if isinstance(ll, dict) and ll.get("mtls_profile") == old_name:
                    ll["mtls_profile"] = new_name
                    changed = True

    elif category == "authorization":
        for r in ui_s.get("authorization_rules") or []:
            if r.get("profile") == old_name:
                r["profile"] = new_name
                changed = True
        for s in http_servers:
            if s.get("authorization_profile") == old_name:
                s["authorization_profile"] = new_name
                changed = True
            for loc in s.get("locations") or []:
                if loc.get("authorization_profile") == old_name:
                    loc["authorization_profile"] = new_name
                    changed = True

    elif category == "rate_limit":
        for r in ui_s.get("rate_limit_rules") or []:
            if r.get("profile") == old_name:
                r["profile"] = new_name
                changed = True
        for s in http_servers:
            for loc in s.get("locations") or []:
                if loc.get("rate_limit_profile") == old_name:
                    loc["rate_limit_profile"] = new_name
                    changed = True

    elif category == "waf":
        waf_blocks = [
            ui_s.get("server_waf"),
            ui_s.get("location_waf"),
            *(s.get("waf") for s in http_servers),
            *(loc.get("waf") for s in http_servers for loc in (s.get("locations") or [])),
        ]
        target_field = "log_profile_name" if sub == "log_profile" else "policy"
        for w in waf_blocks:
            if isinstance(w, dict) and w.get(target_field) == old_name:
                w[target_field] = new_name
                changed = True

    elif category == "certificates":
        field_key = "key" if (asset_type or sub) == "key" else "certificate"
        listen_top = ui_s.get("listen")
        if isinstance(listen_top, dict) and listen_top.get(field_key) == old_name:
            listen_top[field_key] = new_name
            changed = True
        for s in http_servers + l4_servers:
            sl = s.get("listen")
            if isinstance(sl, dict) and sl.get(field_key) == old_name:
                sl[field_key] = new_name
                changed = True

    elif category == "cache":
        for r in ui_s.get("cache_rules") or []:
            if r.get("profile") == old_name:
                r["profile"] = new_name
                changed = True
        for s in http_servers:
            for loc in s.get("locations") or []:
                if loc.get("cache_profile") == old_name:
                    loc["cache_profile"] = new_name
                    changed = True

    elif category == "logging":
        if sub == "stream":
            for ls in l4_servers:
                if ls.get("log_profile") == old_name:
                    ls["log_profile"] = new_name
                    changed = True
        else:
            for fk in ("server_log_profile", "apigw_log_profile"):
                if ui_s.get(fk) == old_name:
                    ui_s[fk] = new_name
                    changed = True
            for s in http_servers:
                if s.get("log_profile") == old_name:
                    s["log_profile"] = new_name
                    changed = True
                for loc in s.get("locations") or []:
                    if loc.get("log_profile") == old_name:
                        loc["log_profile"] = new_name
                        changed = True

    elif category == "njs":
        norm_old = old_name.replace(" ", "_")
        hook_lists = [
            ui_s.get("http_njs") or [],
            ui_s.get("server_njs") or [],
            ui_s.get("location_njs") or [],
            *(s.get("njs") or [] for s in http_servers),
            *(loc.get("njs") or [] for s in http_servers for loc in (s.get("locations") or [])),
        ]
        for hl in hook_lists:
            for h in hl:
                if isinstance(h, dict) and str(h.get("profile") or "").strip() in (old_name, norm_old):
                    h["profile"] = new_name
                    changed = True

    return changed


def rename_profile_in_declaration(
    decl: dict[str, Any],
    category: str,
    subtype: str,
    asset_type: str,
    old_name: str,
    new_name: str,
) -> bool:
    """Mutate compiled ``.declaration`` *decl* in-place, replacing *old_name* references with *new_name*."""
    if not decl or not old_name or not new_name or old_name == new_name:
        return False
    changed = False
    sub = (subtype or "").strip().lower()
    http_d = decl.get("http") or {}
    l4_d = decl.get("layer4") or {}

    if category == "resolvers":
        for r in decl.get("resolvers") or []:
            if r.get("name") == old_name:
                r["name"] = new_name
                changed = True
        if http_d.get("resolver") == old_name:
            http_d["resolver"] = new_name
            changed = True
        for item in (
            (http_d.get("upstreams") or [])
            + (http_d.get("servers") or [])
            + (l4_d.get("upstreams") or [])
            + (l4_d.get("servers") or [])
        ):
            if item.get("resolver") == old_name:
                item["resolver"] = new_name
                changed = True

    elif category == "authentication":
        if sub == "server":
            for a in ((decl.get("authentication") or {}).get("server") or []) + (
                ((l4_d.get("authentication") or {}).get("server") or [])
            ):
                if a.get("name") == old_name:
                    a["name"] = new_name
                    changed = True

            def _walk_sot(node: Any) -> None:
                nonlocal changed
                if isinstance(node, dict):
                    if isinstance(node.get("authentication"), list):
                        for ar in node["authentication"]:
                            if isinstance(ar, dict) and ar.get("profile") == old_name:
                                ar["profile"] = new_name
                                changed = True
                    if isinstance(node.get("authentication"), dict):
                        srv_ref = node["authentication"].get("server")
                        if isinstance(srv_ref, dict) and srv_ref.get("profile") == old_name:
                            srv_ref["profile"] = new_name
                            changed = True
                    for val in node.values():
                        _walk_sot(val)
                elif isinstance(node, list):
                    for el in node:
                        _walk_sot(el)

            _walk_sot(decl)
        else:
            for a in (decl.get("authentication") or {}).get("client") or []:
                if a.get("name") == old_name:
                    a["name"] = new_name
                    changed = True
            for s in (http_d.get("servers") or []) + (l4_d.get("servers") or []):
                tls_b = (s.get("listen") or {}).get("tls") or {}
                if tls_b.get("mtls") == old_name:
                    tls_b["mtls"] = new_name
                    changed = True
                for c_ref in ((tls_b.get("authentication") or {}).get("client") or []):
                    if c_ref.get("profile") == old_name:
                        c_ref["profile"] = new_name
                        changed = True
                for c_ref in ((s.get("authentication") or {}).get("client") or []):
                    if c_ref.get("profile") == old_name:
                        c_ref["profile"] = new_name
                        changed = True
                for c_ref in (((s.get("apigw") or {}).get("authentication") or {}).get("client") or []):
                    if c_ref.get("profile") == old_name:
                        c_ref["profile"] = new_name
                        changed = True
                for loc in s.get("locations") or []:
                    for c_ref in ((loc.get("authentication") or {}).get("client") or []):
                        if c_ref.get("profile") == old_name:
                            c_ref["profile"] = new_name
                            changed = True
                    for c_ref in (((loc.get("apigateway") or {}).get("authentication") or {}).get("client") or []):
                        if c_ref.get("profile") == old_name:
                            c_ref["profile"] = new_name
                            changed = True

    elif category == "authorization":
        for a in decl.get("authorization") or []:
            if a.get("name") == old_name:
                a["name"] = new_name
                changed = True
        for s in http_d.get("servers") or []:
            if (s.get("authorization") or {}).get("profile") == old_name:
                s["authorization"]["profile"] = new_name
                changed = True
            for r in (s.get("apigw") or {}).get("authorization") or []:
                if r.get("profile") == old_name:
                    r["profile"] = new_name
                    changed = True
            for loc in s.get("locations") or []:
                if (loc.get("authorization") or {}).get("profile") == old_name:
                    loc["authorization"]["profile"] = new_name
                    changed = True
                for r in (loc.get("apigateway") or {}).get("authorization") or []:
                    if r.get("profile") == old_name:
                        r["profile"] = new_name
                        changed = True

    elif category == "rate_limit":
        for r in http_d.get("rate_limit") or []:
            if r.get("name") == old_name:
                r["name"] = new_name
                changed = True
        for s in http_d.get("servers") or []:
            for r in (s.get("apigw") or {}).get("rate_limit") or []:
                if r.get("profile") == old_name:
                    r["profile"] = new_name
                    changed = True
            for loc in s.get("locations") or []:
                if (loc.get("rate_limit") or {}).get("profile") == old_name:
                    loc["rate_limit"]["profile"] = new_name
                    changed = True
                for r in (loc.get("apigateway") or {}).get("rate_limit") or []:
                    if r.get("profile") == old_name:
                        r["profile"] = new_name
                        changed = True

    elif category == "waf":
        if sub == "log_profile":
            for lp in http_d.get("log_profiles") or []:
                if (lp.get("app_protect") or {}).get("name") == old_name:
                    lp["app_protect"]["name"] = new_name
                    changed = True
            for s in http_d.get("servers") or []:
                for w in [
                    s.get("waf"),
                    s.get("app_protect"),
                    *(loc.get("waf") for loc in (s.get("locations") or [])),
                    *(loc.get("app_protect") for loc in (s.get("locations") or [])),
                ]:
                    if isinstance(w, dict):
                        if isinstance(w.get("log"), dict) and w["log"].get("profile_name") == old_name:
                            w["log"]["profile_name"] = new_name
                            changed = True
                        for lg in ((w.get("security_logs") or {}).get("logs") or []):
                            if lg.get("profile") == old_name:
                                lg["profile"] = new_name
                                changed = True
        else:
            for p in http_d.get("policies") or []:
                if p.get("name") == old_name:
                    p["name"] = new_name
                    changed = True
            for s in http_d.get("servers") or []:
                for w in [
                    s.get("waf"),
                    s.get("app_protect"),
                    *(loc.get("waf") for loc in (s.get("locations") or [])),
                    *(loc.get("app_protect") for loc in (s.get("locations") or [])),
                ]:
                    if isinstance(w, dict) and w.get("policy") == old_name:
                        w["policy"] = new_name
                        changed = True

    elif category == "certificates":
        ctype = "key" if (asset_type or sub) == "key" else "certificate"
        for c in decl.get("certificates") or []:
            if c.get("name") == old_name and str(c.get("type") or ctype).lower() == ctype:
                c["name"] = new_name
                changed = True
        for s in (http_d.get("servers") or []) + (l4_d.get("servers") or []):
            tls_b = (s.get("listen") or {}).get("tls") or {}
            if tls_b.get(ctype) == old_name:
                tls_b[ctype] = new_name
                changed = True

    elif category == "cache":
        for c in http_d.get("cache") or []:
            if c.get("name") == old_name:
                c["name"] = new_name
                changed = True
        for s in http_d.get("servers") or []:
            for r in (s.get("apigw") or {}).get("cache") or []:
                if r.get("profile") == old_name:
                    r["profile"] = new_name
                    changed = True
            for loc in s.get("locations") or []:
                if loc.get("cache") == old_name:
                    loc["cache"] = new_name
                    changed = True
                for r in (loc.get("apigateway") or {}).get("cache") or []:
                    if r.get("profile") == old_name:
                        r["profile"] = new_name
                        changed = True

    elif category == "njs":
        norm_old = old_name.replace(" ", "_")
        norm_new = new_name.replace(" ", "_")
        for p in http_d.get("njs_profiles") or []:
            if str(p.get("name") or "").strip() in (old_name, norm_old):
                p["name"] = new_name
                changed = True
        for h in (
            (http_d.get("njs") or [])
            + [hk for s in (http_d.get("servers") or []) for hk in (s.get("njs") or [])]
            + [
                hk
                for s in (http_d.get("servers") or [])
                for loc in (s.get("locations") or [])
                for hk in (loc.get("njs") or [])
            ]
        ):
            if isinstance(h, dict) and str(h.get("profile") or "").strip() in (old_name, norm_old):
                h["profile"] = norm_new
                changed = True

    return changed
