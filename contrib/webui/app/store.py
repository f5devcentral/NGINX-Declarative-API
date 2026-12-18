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
        return {
            "category": str(record.get("category") or ""),
            "subtype": str(record.get("subtype") or ""),
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "data": copy.deepcopy(record.get("data") or {}),
            "ui_meta": copy.deepcopy(record.get("ui_meta") or {}),
        }
    if entity_kind == "deployment":
        norm_ui = {
            k: v
            for k, v in copy.deepcopy(record.get("ui_state") or {}).items()
            if k not in ("deployment_id", "deployment_name", "deployment_description")
        }
        return {
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "use_case": str(record.get("use_case") or ""),
            "declaration": copy.deepcopy(record.get("declaration") or {}),
            "ui_state": norm_ui,
        }
    # composition / full composer (references license strictly by name, never raw JWT)
    return {
        "name": str(record.get("name") or ""),
        "description": str(record.get("description") or ""),
        "output_id": str(record.get("output_id") or ""),
        "output_name": str(record.get("output_name") or ""),
        "deployment_id": str(record.get("deployment_id") or ""),
        "deployment_name": str(record.get("deployment_name") or ""),
        "license_name": str(record.get("license_name") or ""),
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
        record["git_sync"] = copy.deepcopy(explicit_git_sync)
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
                    "deployments_invalid_total": 0,
                    "deployments_api_gateway_invalid": 0,
                    "deployments_reverse_proxy_invalid": 0,
                    "deployments_stream_invalid": 0,
                    "compositions": 0,
                    "compositions_invalid": 0,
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
        agw_invalid = sum(1 for d in deployments if d.get("use_case") == "api_gateway" and d.get("invalid"))
        rp_invalid = sum(1 for d in deployments if d.get("use_case") == "reverse_proxy" and d.get("invalid"))
        stream_invalid = sum(1 for d in deployments if d.get("use_case") == "stream" and d.get("invalid"))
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
        compositions_invalid = sum(1 for c in compositions if c.get("invalid"))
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
                "deployments_invalid_total": agw_invalid + rp_invalid + stream_invalid,
                "deployments_api_gateway_invalid": agw_invalid,
                "deployments_reverse_proxy_invalid": rp_invalid,
                "deployments_stream_invalid": stream_invalid,
                "compositions": compositions_count,
                "compositions_invalid": compositions_invalid,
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
        raw = self._client.hget(self._outputs_key(), output_id)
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
        oid = (output_id or "").strip() or str(uuid.uuid4())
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
        if existing and existing.get("name") != record["name"]:
            for comp in self.find_compositions_using_output(oid):
                prev_comp = copy.deepcopy(comp)
                comp["output_name"] = record["name"]
                comp["updated_at"] = now
                _recompute_record_git_sync("composition", comp, prev_comp)
                self._client.hset(self._compositions_key(), comp["id"], json.dumps(comp))
        return record

    def delete_output(self, output_id: str) -> bool:
        existing = self.get_output(output_id)
        if existing:
            out_name = existing.get("name", output_id)
            for comp in self.find_compositions_using_output(output_id):
                self.mark_composition_invalid(
                    comp["id"],
                    f"Referenced Output Profile '{out_name}' was deleted.",
                )
        return bool(self._client.hdel(self._outputs_key(), output_id))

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
        raw = self._client.hget(self._profiles_key(category), profile_id)
        return json.loads(raw) if raw else None

    def find_profile_by_name(
        self,
        category: str,
        profile_name: str,
        subtype: str | None = None,
    ) -> dict[str, Any] | None:
        for item in self.list_profiles(category):
            if item.get("name") == profile_name:
                if subtype is None or item.get("subtype") == subtype:
                    return item
        return None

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
        pid = (profile_id or "").strip() or str(uuid.uuid4())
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
        resolved_meta = (
            dict(ui_meta)
            if ui_meta is not None
            else dict((existing or {}).get("ui_meta") or {})
        )
        record = {
            "id": pid,
            "category": category,
            "subtype": subtype,
            "name": clean_name,
            "description": description.strip(),
            "data": data,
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

        if existing and existing.get("name") and existing["name"] != clean_name:
            self._cascade_profile_rename(category, existing, record)
        return record

    def _cascade_profile_rename(
        self,
        category: str,
        old_rec: dict[str, Any],
        new_rec: dict[str, Any],
    ) -> None:
        """Update all Deployments (and dependent SoT Profiles) referencing *old_rec* to use *new_rec*'s name."""
        old_name = str(old_rec.get("name") or "").strip()
        new_name = str(new_rec.get("name") or "").strip()
        if not old_name or not new_name or old_name == new_name:
            return
        subtype = str(new_rec.get("subtype") or old_rec.get("subtype") or "").strip().lower()
        asset_type = str((new_rec.get("data") or {}).get("type") or subtype or "certificate").strip().lower()
        now = utc_now_iso()

        # If a server/SoT authentication profile was renamed, also cascade inside WAF/TLS/njs profiles
        if category == "authentication" and subtype == "server":
            for dep_cat in ("waf", "certificates", "njs"):
                for p_rec in self.list_profiles(dep_cat):
                    prev_p = copy.deepcopy(p_rec)
                    if _rename_sot_auth_in_profile_record(p_rec, old_name, new_name):
                        p_rec["updated_at"] = now
                        _recompute_record_git_sync("profile", p_rec, prev_p)
                        self._client.hset(self._profiles_key(dep_cat), p_rec["id"], json.dumps(p_rec))

        matching_deps = self.find_deployments_using_profile(category, old_rec)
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
            ui_changed = rename_profile_in_ui_state(ui_s, category, subtype, asset_type, old_name, new_name)
            decl_changed = rename_profile_in_declaration(decl, category, subtype, asset_type, old_name, new_name)
            if not ui_changed and not decl_changed:
                continue

            if ui_s and not dep.get("invalid"):
                try:
                    uc = dep.get("use_case")
                    if uc == "api_gateway":
                        decl = build_api_gateway_declaration(ui_s, self)
                    elif uc == "stream":
                        decl = build_stream_declaration(ui_s, self)
                    elif uc == "reverse_proxy":
                        decl = build_reverse_proxy_declaration(ui_s, self)
                except Exception:
                    pass

            prev_dep = copy.deepcopy(dep)
            dep["ui_state"] = ui_s
            dep["declaration"] = decl
            dep["updated_at"] = now
            _recompute_record_git_sync("deployment", dep, prev_dep)
            self._client.hset(self._deployments_key(), dep["id"], json.dumps(dep))

    def delete_profile(self, category: str, profile_id: str) -> bool:
        existing = self.get_profile(category, profile_id)
        if existing:
            prof_name = existing.get("name", profile_id)
            for dep in self.find_deployments_using_profile(category, existing):
                self.mark_deployment_invalid(
                    dep["id"],
                    f"Referenced {category} profile '{prof_name}' was deleted.",
                )
        return bool(self._client.hdel(self._profiles_key(category), profile_id))

    def find_deployments_using_profile(
        self,
        category: str,
        profile_rec: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Return all saved Deployments referencing *profile_rec* via UI state or compiled declaration."""
        matched: list[dict[str, Any]] = []
        for dep in self.list_deployments():
            if deployment_uses_profile(dep, category, profile_rec):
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
        raw = self._client.hget(self._deployments_key(), deployment_id)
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
        did = (deployment_id or "").strip() or str(uuid.uuid4())
        existing = self.get_deployment(did)
        now = utc_now_iso()
        clean_ui_state = copy.deepcopy(ui_state) if ui_state else {}
        if clean_ui_state:
            clean_ui_state["deployment_id"] = did
        record = {
            "id": did,
            "name": name.strip() or f"{use_case}-{did[:8]}",
            "description": description.strip(),
            "use_case": use_case,
            "declaration": declaration,
            "ui_state": clean_ui_state,
            "invalid": False,
            "invalid_reasons": [],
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
        if existing and existing.get("name") != record["name"]:
            for comp in self.find_compositions_using_deployment(did):
                prev_comp = copy.deepcopy(comp)
                comp["deployment_name"] = record["name"]
                comp["updated_at"] = now
                _recompute_record_git_sync("composition", comp, prev_comp)
                self._client.hset(self._compositions_key(), comp["id"], json.dumps(comp))
        return record

    def mark_deployment_invalid(self, deployment_id: str, reason: str) -> dict[str, Any] | None:
        """Flag an existing Deployment as invalid in Redis with a descriptive reason."""
        rec = self.get_deployment(deployment_id)
        if not rec:
            return None
        reasons = list(rec.get("invalid_reasons") or [])
        if reason and reason not in reasons:
            reasons.append(reason)
        rec["invalid"] = True
        rec["invalid_reasons"] = reasons
        rec["updated_at"] = utc_now_iso()
        self._client.hset(self._deployments_key(), deployment_id, json.dumps(rec))
        return rec

    def delete_deployment(self, deployment_id: str) -> bool:
        existing = self.get_deployment(deployment_id)
        if existing:
            dep_name = existing.get("name", deployment_id)
            for comp in self.find_compositions_using_deployment(deployment_id):
                self.mark_composition_invalid(
                    comp["id"],
                    f"Referenced Deployment '{dep_name}' was deleted.",
                )
        return bool(self._client.hdel(self._deployments_key(), deployment_id))

    # ------------------------------------------------------------------
    # Saved Composers (.output + .declaration pairs)
    # ------------------------------------------------------------------

    def list_compositions(self) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._compositions_key())
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return items

    def get_composition(self, composition_id: str) -> dict[str, Any] | None:
        raw = self._client.hget(self._compositions_key(), composition_id)
        return json.loads(raw) if raw else None

    def save_composition(
        self,
        name: str,
        output_id: str,
        deployment_id: str,
        description: str = "",
        dapi_url: str = "",
        config_uid: str = "",
        license_name: str | None = None,
        composition_id: str | None = None,
        git_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Composer name is required.")
        cid = (composition_id or "").strip() or str(uuid.uuid4())
        existing = self.get_composition(cid)
        now = utc_now_iso()
        oid_clean = output_id.strip()
        did_clean = deployment_id.strip()
        out_rec = self.get_output(oid_clean) if oid_clean else None
        dep_rec = self.get_deployment(did_clean) if did_clean else None

        if license_name is None:
            resolved_lic_name = str((existing or {}).get("license_name") or "").strip()
        else:
            resolved_lic_name = license_name.strip()

        lic_rec = self.find_license_by_name(resolved_lic_name) if resolved_lic_name else None
        if resolved_lic_name and lic_rec is None and git_sync is None:
            raise ValueError(f"NGINX License '{resolved_lic_name}' not found in Redis.")

        invalid_flag = False
        invalid_reasons: list[str] = []
        if resolved_lic_name and lic_rec is None:
            invalid_flag = True
            invalid_reasons.append(f"Referenced NGINX License '{resolved_lic_name}' does not exist in local Redis.")

        record = {
            "id": cid,
            "name": clean_name,
            "description": description.strip(),
            "output_id": oid_clean,
            "output_name": out_rec["name"] if out_rec else str((existing or {}).get("output_name") or ""),
            "deployment_id": did_clean,
            "deployment_name": dep_rec["name"] if dep_rec else str((existing or {}).get("deployment_name") or ""),
            "license_name": resolved_lic_name,
            "dapi_url": dapi_url.strip(),
            "config_uid": config_uid.strip(),
            "invalid": invalid_flag,
            "invalid_reasons": invalid_reasons,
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

    def mark_composition_invalid(self, composition_id: str, reason: str) -> dict[str, Any] | None:
        """Flag an existing Full Composer entry as invalid in Redis with a descriptive reason."""
        rec = self.get_composition(composition_id)
        if not rec:
            return None
        reasons = list(rec.get("invalid_reasons") or [])
        if reason and reason not in reasons:
            reasons.append(reason)
        rec["invalid"] = True
        rec["invalid_reasons"] = reasons
        rec["updated_at"] = utc_now_iso()
        self._client.hset(self._compositions_key(), composition_id, json.dumps(rec))
        return rec

    def find_compositions_using_deployment(self, deployment_id: str) -> list[dict[str, Any]]:
        """Return all Full Composer entries referencing *deployment_id*."""
        target = (deployment_id or "").strip()
        if not target:
            return []
        return [c for c in self.list_compositions() if c.get("deployment_id") == target]

    def find_compositions_using_output(self, output_id: str) -> list[dict[str, Any]]:
        """Return all Full Composer entries referencing *output_id*."""
        target = (output_id or "").strip()
        if not target:
            return []
        return [c for c in self.list_compositions() if c.get("output_id") == target]

    def find_compositions_using_license(self, license_name: str) -> list[dict[str, Any]]:
        """Return all Full Composer entries referencing *license_name*."""
        target = (license_name or "").strip()
        if not target:
            return []
        return [c for c in self.list_compositions() if str(c.get("license_name") or "").strip() == target]

    def delete_composition(self, composition_id: str) -> bool:
        return bool(self._client.hdel(self._compositions_key(), composition_id))

    # ------------------------------------------------------------------
    # NGINX Licenses (.output.license — Strictly Redis-Only, Never GitHub)
    # ------------------------------------------------------------------

    def list_licenses(self) -> list[dict[str, Any]]:
        raw_map = self._client.hgetall(self._licenses_key())
        items = [json.loads(v) for v in raw_map.values()]
        items.sort(key=lambda x: (x.get("name", "").lower(), x.get("updated_at", "")))
        return items

    def get_license(self, license_id: str) -> dict[str, Any] | None:
        raw = self._client.hget(self._licenses_key(), license_id)
        return json.loads(raw) if raw else None

    def find_license_by_name(self, license_name: str) -> dict[str, Any] | None:
        target = (license_name or "").strip()
        if not target:
            return None
        for item in self.list_licenses():
            if item.get("name") == target:
                return item
        return None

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
        lid = (license_id or "").strip() or str(uuid.uuid4())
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

        # Cascade license name rename to referencing Full Composers
        if existing and existing.get("name") and existing["name"] != clean_name:
            old_name = existing["name"]
            for comp in self.find_compositions_using_license(old_name):
                prev_comp = copy.deepcopy(comp)
                comp["license_name"] = clean_name
                comp["updated_at"] = now
                _recompute_record_git_sync("composition", comp, prev_comp)
                self._client.hset(self._compositions_key(), comp["id"], json.dumps(comp))

        # Clear missing-license invalidation on Full Composers that already reference clean_name
        for comp in self.find_compositions_using_license(clean_name):
            if comp.get("invalid"):
                remaining = [
                    r
                    for r in (comp.get("invalid_reasons") or [])
                    if f"NGINX License '{clean_name}'" not in str(r)
                ]
                out_ok = bool(comp.get("output_id") and self.get_output(comp["output_id"]))
                dep_rec = self.get_deployment(comp["deployment_id"]) if comp.get("deployment_id") else None
                dep_ok = bool(dep_rec and not dep_rec.get("invalid"))
                if not remaining and out_ok and dep_ok:
                    comp["invalid"] = False
                    comp["invalid_reasons"] = []
                    self._client.hset(self._compositions_key(), comp["id"], json.dumps(comp))
                elif len(remaining) != len(comp.get("invalid_reasons") or []):
                    comp["invalid_reasons"] = remaining
                    self._client.hset(self._compositions_key(), comp["id"], json.dumps(comp))

        return record

    def delete_license(self, license_id: str) -> bool:
        existing = self.get_license(license_id)
        if existing:
            lic_name = existing.get("name", license_id)
            for comp in self.find_compositions_using_license(lic_name):
                self.mark_composition_invalid(
                    comp["id"],
                    f"Referenced NGINX License '{lic_name}' was deleted.",
                )
        return bool(self._client.hdel(self._licenses_key(), license_id))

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
        raw = self._client.hget(self._github_profiles_key(), profile_id)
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
        gid = (profile_id or "").strip() or str(uuid.uuid4())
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
        self._client.hset(self._github_profiles_key(), profile_id, json.dumps(rec))
        return rec

    def delete_github_profile(self, profile_id: str) -> bool:
        return bool(self._client.hdel(self._github_profiles_key(), profile_id))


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


def deployment_uses_profile(
    dep: dict[str, Any],
    category: str,
    profile_rec: dict[str, Any],
) -> bool:
    """Return True if *dep* references *profile_rec* in its UI state or compiled ``.declaration``."""
    prof_name = str(profile_rec.get("name") or "").strip()
    if not prof_name:
        return False
    subtype = str(profile_rec.get("subtype") or "").strip().lower()
    data = profile_rec.get("data") or {}
    ui_s = dep.get("ui_state") or {}
    decl = dep.get("declaration") or {}
    http_d = decl.get("http") or {}
    l4_d = decl.get("layer4") or {}
    http_servers = ui_s.get("http_servers") or []
    l4_servers = ui_s.get("layer4_servers") or ui_s.get("servers") or []
    l4_upstreams = ui_s.get("layer4_upstreams") or ui_s.get("upstreams") or []

    if category == "resolvers":
        if ui_s.get("resolver_profile") == prof_name:
            return True
        if any(u.get("resolver") == prof_name for u in (ui_s.get("http_upstreams") or []) + l4_upstreams):
            return True
        if any(s.get("resolver") == prof_name for s in http_servers + l4_servers):
            return True
        if http_d.get("resolver") == prof_name:
            return True
        return any(r.get("name") == prof_name for r in (decl.get("resolvers") or []))

    if category == "authentication":
        if subtype == "server":
            if ui_s.get("openapi_source_type") == "url" and ui_s.get("openapi_server_auth_profile") == prof_name:
                return True
            if any(
                loc.get("server_auth_profile") == prof_name
                for s in http_servers
                for loc in (s.get("locations") or [])
            ):
                return True
            if any(
                it.get("snippet_mode") == "url" and it.get("snippet_server_auth") == prof_name
                for it in l4_upstreams + l4_servers
            ):
                return True
            srv_auths = ((decl.get("authentication") or {}).get("server") or []) + (
                ((l4_d.get("authentication") or {}).get("server") or [])
            )
            return any(a.get("name") == prof_name for a in srv_auths)

        # Client authentication (JWT, mTLS, OIDC)
        if prof_name in ((ui_s.get("authentication") or {}).get("client_profiles") or []):
            return True
        listen_top = ui_s.get("listen") or {}
        if listen_top.get("tls_enabled") and listen_top.get("mtls_profile") == prof_name:
            return True
        for s in http_servers:
            if prof_name in (s.get("client_auth_profiles") or []):
                return True
            sl = s.get("listen") or {}
            if sl.get("tls_enabled") and sl.get("mtls_profile") == prof_name:
                return True
            for loc in s.get("locations") or []:
                if prof_name in (loc.get("client_auth_profiles") or []):
                    return True
        for ls in l4_servers:
            ll = ls.get("listen") or {}
            if ll.get("tls_enabled") and ll.get("mtls_profile") == prof_name:
                return True
        return any(a.get("name") == prof_name for a in ((decl.get("authentication") or {}).get("client") or []))

    if category == "authorization":
        if any(r.get("profile") == prof_name for r in (ui_s.get("authorization_rules") or [])):
            return True
        for s in http_servers:
            if s.get("authorization_profile") == prof_name:
                return True
            if any(loc.get("authorization_profile") == prof_name for loc in (s.get("locations") or [])):
                return True
        return any(a.get("name") == prof_name for a in (decl.get("authorization") or []))

    if category == "rate_limit":
        if any(r.get("profile") == prof_name for r in (ui_s.get("rate_limit_rules") or [])):
            return True
        if any(
            loc.get("rate_limit_profile") == prof_name
            for s in http_servers
            for loc in (s.get("locations") or [])
        ):
            return True
        return any(r.get("name") == prof_name for r in (http_d.get("rate_limit") or []))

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
                and w.get("log_profile_name") == prof_name
                for w in waf_blocks
            ):
                return True
            return any(
                (lp.get("app_protect") or {}).get("name") == prof_name
                for lp in (http_d.get("log_profiles") or [])
            )
        if any(isinstance(w, dict) and w.get("enabled") and w.get("policy") == prof_name for w in waf_blocks):
            return True
        return any(p.get("name") == prof_name for p in (http_d.get("policies") or []))

    if category == "certificates":
        asset_type = str(data.get("type") or subtype or "certificate").strip().lower()
        field_key = "key" if asset_type == "key" else "certificate"
        listen_top = ui_s.get("listen") or {}
        if listen_top.get("tls_enabled") and listen_top.get(field_key) == prof_name:
            return True
        for s in http_servers:
            sl = s.get("listen") or {}
            if sl.get("tls_enabled") and sl.get(field_key) == prof_name:
                return True
        for ls in l4_servers:
            ll = ls.get("listen") or {}
            if ll.get("tls_enabled") and ll.get("protocol", "tcp") == "tcp" and ll.get(field_key) == prof_name:
                return True
        return any(
            c.get("name") == prof_name and str(c.get("type") or asset_type).lower() == asset_type
            for c in (decl.get("certificates") or [])
        )

    if category == "cache":
        if any(r.get("profile") == prof_name for r in (ui_s.get("cache_rules") or [])):
            return True
        if any(
            loc.get("cache_profile") == prof_name
            for s in http_servers
            for loc in (s.get("locations") or [])
        ):
            return True
        return any(c.get("name") == prof_name for c in (http_d.get("cache") or []))

    if category == "logging":
        if subtype == "stream":
            return any(ls.get("log_profile") == prof_name for ls in l4_servers)
        if ui_s.get("server_log_profile") == prof_name or ui_s.get("apigw_log_profile") == prof_name:
            return True
        for s in http_servers:
            if s.get("log_profile") == prof_name:
                return True
            if any(loc.get("log_profile") == prof_name for loc in (s.get("locations") or [])):
                return True
        return False

    if category == "njs":
        norm_njs = prof_name.replace(" ", "_")
        hook_lists = [
            ui_s.get("http_njs") or [],
            ui_s.get("server_njs") or [],
            ui_s.get("location_njs") or [],
            *(s.get("njs") or [] for s in http_servers),
            *(loc.get("njs") or [] for s in http_servers for loc in (s.get("locations") or [])),
        ]
        if any(
            isinstance(h, dict) and str(h.get("profile") or "").strip() in (prof_name, norm_njs)
            for hl in hook_lists
            for h in hl
        ):
            return True
        return any(
            str(p.get("name") or "").strip() in (prof_name, norm_njs)
            for p in (http_d.get("njs_profiles") or [])
        )

    return False


def _rename_sot_auth_in_profile_record(rec: dict[str, Any], old_name: str, new_name: str) -> bool:
    changed = False
    d = rec.get("data") or {}
    meta = rec.get("ui_meta") or {}
    if meta.get("server_auth") == old_name:
        meta["server_auth"] = new_name
        changed = True
    for ver in d.get("versions") or []:
        for ar in ((ver.get("contents") or {}).get("authentication") or []):
            if ar.get("profile") == old_name:
                ar["profile"] = new_name
                changed = True
    for ar in ((d.get("contents") or {}).get("authentication") or []):
        if ar.get("profile") == old_name:
            ar["profile"] = new_name
            changed = True
    for ar in ((d.get("file") or {}).get("authentication") or []):
        if ar.get("profile") == old_name:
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
