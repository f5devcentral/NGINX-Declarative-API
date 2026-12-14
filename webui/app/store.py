"""Redis persistence layer for Output Profiles, Reusable Profiles, and Deployments."""

from __future__ import annotations

import copy
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import redis

from app.config import Settings, get_settings

PROFILE_CATEGORIES: tuple[str, ...] = (
    "authentication",
    "authorization",
    "rate_limit",
    "resolvers",
    "waf",
    "certificates",
    "cache",
    "logging",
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
                "counts": {
                    "outputs": 0,
                    "profiles_total": 0,
                    "profiles_by_category": {c: 0 for c in PROFILE_CATEGORIES},
                    "deployments_total": 0,
                    "deployments_api_gateway": 0,
                    "deployments_reverse_proxy": 0,
                    "deployments_stream": 0,
                    "compositions": 0,
                },
            }

        outputs_count = int(self._client.hlen(self._outputs_key()))
        by_cat: dict[str, int] = {}
        for cat in PROFILE_CATEGORIES:
            by_cat[cat] = int(self._client.hlen(self._profiles_key(cat)))

        deployments = self.list_deployments()
        agw_count = sum(1 for d in deployments if d.get("use_case") == "api_gateway")
        rp_count = sum(1 for d in deployments if d.get("use_case") == "reverse_proxy")
        stream_count = sum(1 for d in deployments if d.get("use_case") == "stream")
        compositions_count = int(self._client.hlen(self._compositions_key()))

        return {
            "redis_connected": True,
            "redis_target": detail,
            "redis_latency_ms": latency_ms,
            "redis_error": None,
            "api_version": self.settings.api_version,
            "dapi_base_url": self.settings.dapi_base_url,
            "counts": {
                "outputs": outputs_count,
                "profiles_total": sum(by_cat.values()),
                "profiles_by_category": by_cat,
                "deployments_total": len(deployments),
                "deployments_api_gateway": agw_count,
                "deployments_reverse_proxy": rp_count,
                "deployments_stream": stream_count,
                "compositions": compositions_count,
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
        self._client.hset(self._outputs_key(), oid, json.dumps(record))
        return record

    def delete_output(self, output_id: str) -> bool:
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
        record = {
            "id": pid,
            "category": category,
            "subtype": subtype,
            "name": clean_name,
            "description": description.strip(),
            "data": data,
            "ui_meta": ui_meta or {},
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self._client.hset(key, pid, json.dumps(record))
        return record

    def delete_profile(self, category: str, profile_id: str) -> bool:
        return bool(self._client.hdel(self._profiles_key(category), profile_id))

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
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self._client.hset(self._deployments_key(), did, json.dumps(record))
        return record

    def delete_deployment(self, deployment_id: str) -> bool:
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
        composition_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Composer name is required.")
        cid = (composition_id or "").strip() or str(uuid.uuid4())
        existing = self.get_composition(cid)
        now = utc_now_iso()
        record = {
            "id": cid,
            "name": clean_name,
            "description": description.strip(),
            "output_id": output_id.strip(),
            "deployment_id": deployment_id.strip(),
            "dapi_url": dapi_url.strip(),
            "config_uid": config_uid.strip(),
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self._client.hset(self._compositions_key(), cid, json.dumps(record))
        return record

    def delete_composition(self, composition_id: str) -> bool:
        return bool(self._client.hdel(self._compositions_key(), composition_id))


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
