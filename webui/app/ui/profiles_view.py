"""Reusable Configuration Profiles SPA views backed by Redis."""

from __future__ import annotations

import base64
import json
from typing import Any, Callable

from nicegui import ui

from app.builder import validate_reusable_profile
from app.schemas_v57 import is_base64
from app.store import RedisStore
from app.ui.theme import LiveJsonPanel, copy_to_clipboard, page_title_bar

SAMPLE_WAF_POLICY_JSON = json.dumps(
    {
        "policy": {
            "name": "strict_api_waf",
            "template": {"name": "POLICY_TEMPLATE_NGINX_BASE"},
            "applicationLanguage": "utf-8",
            "enforcementMode": "blocking",
        }
    },
    indent=2,
)

CATEGORY_META: dict[str, dict[str, str]] = {
    "authentication": {
        "title": "Authentication Profiles",
        "subtitle": "Reusable Client (JWT, mTLS, OIDC) and Upstream / Source-of-Truth (Bearer, Basic, Header, mTLS) profiles.",
        "icon": "verified_user",
    },
    "authorization": {
        "title": "Authorization Profiles",
        "subtitle": "Reusable JWT claim validation rules with multi-value / regex matching and HTTP 401/403 status control.",
        "icon": "admin_panel_settings",
    },
    "rate_limit": {
        "title": "Rate Limiting Profiles",
        "subtitle": "Reusable NGINX request rate limiting memory zones attachable to HTTP locations and API Gateways.",
        "icon": "speed",
    },
    "resolvers": {
        "title": "DNS Resolver Profiles",
        "subtitle": "Reusable dynamic DNS resolver definitions for HTTP servers, upstreams, API Gateways, and Layer 4 streams.",
        "icon": "dns",
    },
    "waf": {
        "title": "F5 WAF Policies & Log Profiles",
        "subtitle": "Versioned F5 WAF for NGINX (App Protect) security policies and v5.7 security log profiles.",
        "icon": "shield",
    },
    "certificates": {
        "title": "TLS Certificates & Cache Zones",
        "subtitle": "Reusable TLS certificates/keys (.declaration.certificates[]) and HTTP response cache zones (.declaration.http.cache[]).",
        "icon": "lock",
    },
}


def _decode_if_b64(val: str) -> str:
    if val and not val.lower().startswith(("http://", "https://")) and is_base64(val):
        try:
            return base64.b64decode(val).decode("utf-8")
        except Exception:
            return val
    return val


def render_profiles_view(
    category: str,
    store: RedisStore,
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
) -> None:
    """Render the selected reusable profile category editor and Redis list."""
    meta = CATEGORY_META.get(category, CATEGORY_META["authentication"])

    # Local mutable form state tailored per category
    state: dict[str, Any] = _default_state_for(category)

    def _reset_new() -> None:
        state.clear()
        state.update(_default_state_for(category))
        _rebuild_editor()
        _refresh_preview()

    page_title_bar(
        title=meta["title"],
        subtitle=meta["subtitle"],
        icon=meta["icon"],
        actions=lambda: ui.button("New Profile", icon="add", on_click=_reset_new)
        .props("unelevated no-caps color=primary dense")
        .classes("px-3"),
    )

    with ui.row().classes("w-full items-start gap-5 no-wrap max-lg:flex-wrap"):
        with ui.column().classes("flex-1 min-w-[360px] gap-4"):
            list_container = ui.column().classes("w-full gap-2")
            editor_container = ui.column().classes("w-full gap-3")

        with ui.column().classes("w-[420px] max-lg:w-full shrink-0"):
            preview = LiveJsonPanel(
                title="Profile Declaration Snippet",
                is_dark_getter=is_dark_getter,
                register_editor=register_editor,
                height_class="h-[460px]",
            )

    def _compile_profile() -> tuple[str, str, str, dict[str, Any]]:
        """Return ``(effective_category, name, subtype, validated_dict)``."""
        eff_cat = state.get("effective_category", category)
        raw_data, subtype = _extract_data_and_subtype(eff_cat, state)
        prof_name, resolved_sub, clean_data = validate_reusable_profile(eff_cat, subtype, raw_data)
        return eff_cat, prof_name, resolved_sub, clean_data

    def _refresh_preview() -> None:
        eff_cat = state.get("effective_category", category)
        ep = f"/api/v1/profiles/{eff_cat}/{state['id']}" if state.get("id") else ""
        try:
            _, _, _, clean_data = _compile_profile()
            preview.update_preview(payload=clean_data, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=ep)

    def _save_to_redis() -> None:
        try:
            eff_cat, prof_name, resolved_sub, clean_data = _compile_profile()
            saved = store.save_profile(
                category=eff_cat,
                name=prof_name,
                data=clean_data,
                subtype=resolved_sub,
                description=state.get("description", ""),
                profile_id=state.get("id") or None,
            )
            state["id"] = saved["id"]
            ui.notify(f"Saved '{saved['name']}' to Redis ({eff_cat})", type="positive")
            _rebuild_list()
            _rebuild_editor()
            _refresh_preview()
            on_data_changed()
        except Exception as exc:
            ui.notify(f"Profile error: {exc}", type="negative")

    def _delete_item(cat_key: str, pid: str) -> None:
        store.delete_profile(cat_key, pid)
        if state.get("id") == pid:
            state["id"] = ""
        ui.notify("Profile deleted from Redis.", type="info")
        _rebuild_list()
        _rebuild_editor()
        _refresh_preview()
        on_data_changed()

    def _load_item(rec: dict[str, Any]) -> None:
        _populate_state_from_record(category, state, rec)
        _rebuild_editor()
        _refresh_preview()

    def _rebuild_list() -> None:
        list_container.clear()
        with list_container:
            cats_to_list = ["certificates", "cache"] if category == "certificates" else [category]
            items: list[dict[str, Any]] = []
            try:
                for ck in cats_to_list:
                    items.extend(store.list_profiles(ck))
            except Exception as exc:
                ui.label(f"Redis unavailable: {exc}").classes("text-xs text-red-400")
                return

            with ui.card().classes("nd-card w-full p-4 gap-2"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Saved in Redis ({len(items)})").classes("text-sm font-semibold")
                    ui.label("Reusable across API Gateway and Reverse Proxy / LB deployments").classes("text-xs nd-muted")

                if not items:
                    ui.label("No profiles stored in this category yet.").classes("text-xs nd-muted py-2")
                else:
                    for item in items:
                        is_sel = item["id"] == state.get("id")
                        b_cls = "border-emerald-500/60" if is_sel else ""
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3 py-2 gap-2 {b_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click", lambda _, r=item: _load_item(r)
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(item["name"]).classes("text-sm font-semibold")
                                    badge_txt = f"{item.get('subtype') or item.get('category')}"
                                    if item.get("data", {}).get("type"):
                                        badge_txt = f"{badge_txt} · {item['data']['type']}"
                                    ui.badge(badge_txt, color="primary").props("outline").classes("text-[10px]")
                                desc_part = f" · {item['description']}" if item.get("description") else ""
                                ui.label(f"ID: {item['id'][:12]}...{desc_part}").classes("text-[11px] font-mono nd-muted")

                            with ui.row().classes("items-center gap-1"):
                                ep = f"/api/v1/profiles/{item['category']}/{item['id']}"
                                ui.button(
                                    icon="link",
                                    on_click=lambda _, p=ep: copy_to_clipboard(p, f"Copied {p}"),
                                ).props("flat dense round size=sm").tooltip(f"Copy REST path: {ep}")
                                ui.button(
                                    icon="edit",
                                    on_click=lambda _, r=item: _load_item(r),
                                ).props("flat dense round size=sm")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, ck=item["category"], pid=item["id"]: _delete_item(ck, pid),
                                ).props("flat dense round size=sm color=negative")

    def _rebuild_editor() -> None:
        editor_container.clear()
        with editor_container:
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Edit Profile" if state.get("id") else "Create Profile").classes("text-base font-semibold")
                    if state.get("id"):
                        ui.badge(f"ID: {state['id']}", color="primary").props("outline").classes("font-mono text-xs")

                if category == "authentication":
                    _render_auth_fields(state, _rebuild_editor, _refresh_preview)
                elif category == "authorization":
                    _render_authz_fields(state, _rebuild_editor, _refresh_preview)
                elif category == "rate_limit":
                    _render_ratelimit_fields(state, _refresh_preview)
                elif category == "resolvers":
                    _render_resolver_fields(state, _refresh_preview)
                elif category == "waf":
                    server_auth_names = [
                        p["name"]
                        for p in store.list_profiles("authentication")
                        if p.get("subtype") == "server"
                    ]
                    _render_waf_fields(state, server_auth_names, _rebuild_editor, _refresh_preview)
                elif category == "certificates":
                    _render_cert_and_cache_fields(state, _rebuild_editor, _refresh_preview)

                ui.input(
                    "Description / Notes (stored in Redis metadata)",
                    value=state.get("description", ""),
                    on_change=lambda e: state.update({"description": e.value}),
                ).props("outlined dense").classes("w-full")

                with ui.row().classes("w-full items-center justify-end gap-2"):
                    ui.button(
                        "Update Profile in Redis" if state.get("id") else "Save Profile to Redis",
                        icon="save",
                        on_click=_save_to_redis,
                    ).props("unelevated no-caps color=primary")

    _rebuild_list()
    _rebuild_editor()
    _refresh_preview()


# ---------------------------------------------------------------------------
# Category Form Renderers & State Helpers
# ---------------------------------------------------------------------------


def _default_state_for(category: str) -> dict[str, Any]:
    if category == "authentication":
        return {
            "id": "",
            "description": "",
            "effective_category": "authentication",
            "subtype": "client",
            "name": "corp_jwt_auth",
            "client_type": "jwt",
            "jwt_realm": "API Gateway Realm",
            "jwt_key": "https://idp.example.com/.well-known/jwks.json",
            "jwt_type": "signed",
            "jwt_cachetime": 300,
            "jwt_token_location": "$http_authorization",
            "mtls_enabled": "on",
            "mtls_client_cert": "client_ca_bundle",
            "mtls_trusted_ca": "",
            "mtls_ocsp_enabled": "off",
            "mtls_ocsp_responder": "",
            "oidc_issuer": "https://idp.example.com/realms/prod",
            "oidc_client_id": "nginx-gateway",
            "oidc_client_secret": "secret-value",
            "oidc_config_url": "",
            "oidc_redirect_uri": "/oidc_callback",
            "oidc_logout_uri": "/logout",
            "oidc_post_logout_uri": "/",
            "oidc_scope": "openid profile email",
            "oidc_session_timeout": "8h",
            "oidc_userinfo": False,
            "server_type": "token",
            "token_type": "bearer",
            "token_value": "ghp_example_gitops_token",
            "token_location": "X-API-Key",
            "token_username": "",
            "token_password": "",
            "srv_mtls_cert": "upstream_client_cert",
            "srv_mtls_key": "upstream_client_key",
        }
    if category == "authorization":
        return {
            "id": "",
            "description": "",
            "effective_category": "authorization",
            "name": "jwt_admin_rbac",
            "claims": [
                {"name": "roles", "values_csv": "admin, platform-ops", "errorcode": 403},
            ],
        }
    if category == "rate_limit":
        return {
            "id": "",
            "description": "",
            "effective_category": "rate_limit",
            "name": "per_client_100rps",
            "key": "$binary_remote_addr",
            "size": "10m",
            "rate": "100r/s",
        }
    if category == "resolvers":
        return {
            "id": "",
            "description": "",
            "effective_category": "resolvers",
            "name": "coredns_internal",
            "address": "1.1.1.1",
            "valid": "10s",
            "ipv4": True,
            "ipv6": False,
            "timeout": "15s",
        }
    if category == "waf":
        return {
            "id": "",
            "description": "",
            "effective_category": "waf",
            "subtype": "policy",
            "name": "strict_api_waf",
            "active_tag": "v1",
            "versions": [
                {
                    "tag": "v1",
                    "displayName": "Baseline Blocking v1",
                    "description": "Default F5 WAF blocking policy",
                    "content": SAMPLE_WAF_POLICY_JSON,
                    "server_auth": "",
                }
            ],
            "lp_name": "sec_log_all",
            "lp_format": "default",
            "lp_type": "blocked",
            "lp_format_string": "",
            "lp_max_req": "any",
            "lp_max_msg": "5k",
        }
    # certificates & cache helper tab
    return {
        "id": "",
        "description": "",
        "effective_category": "certificates",
        "asset_kind": "certificate",
        "cert_name": "edge_tls_cert",
        "cert_content": "https://gitops.example.com/certs/edge.crt",
        "cache_name": "edge_api_cache",
        "cache_basepath": "/var/cache/nginx",
        "cache_size": "20m",
        "cache_ttl": "10m",
        "cache_max_size": "1g",
        "cache_min_free": "",
    }


def _extract_data_and_subtype(eff_cat: str, s: dict[str, Any]) -> tuple[dict[str, Any], str]:
    if eff_cat == "authentication":
        if s["subtype"] == "client":
            ctype = s["client_type"]
            out: dict[str, Any] = {"name": s["name"].strip(), "type": ctype}
            if ctype == "jwt":
                jwt_obj: dict[str, Any] = {
                    "realm": s["jwt_realm"],
                    "key": s["jwt_key"],
                    "jwt_type": s["jwt_type"],
                    "cachetime": int(s["jwt_cachetime"] or 0),
                }
                if s["jwt_token_location"].strip():
                    jwt_obj["token_location"] = s["jwt_token_location"].strip()
                out["jwt"] = jwt_obj
            elif ctype == "mtls":
                mtls_obj: dict[str, Any] = {
                    "enabled": s["mtls_enabled"],
                    "client_certificates": s["mtls_client_cert"].strip(),
                    "trusted_ca_certificates": s["mtls_trusted_ca"].strip(),
                }
                if s["mtls_ocsp_enabled"] != "off":
                    mtls_obj["ocsp"] = {
                        "enabled": s["mtls_ocsp_enabled"],
                        "responder": s["mtls_ocsp_responder"].strip(),
                    }
                out["mtls"] = mtls_obj
            elif ctype == "oidc":
                oidc_obj: dict[str, Any] = {
                    "issuer": s["oidc_issuer"].strip(),
                    "client_id": s["oidc_client_id"].strip(),
                    "client_secret": s["oidc_client_secret"],
                    "redirect_uri": s["oidc_redirect_uri"].strip() or "/oidc_callback",
                    "scope": s["oidc_scope"].strip() or "openid",
                    "session_timeout": s["oidc_session_timeout"].strip() or "8h",
                    "userinfo": bool(s["oidc_userinfo"]),
                }
                if s["oidc_config_url"].strip():
                    oidc_obj["config_url"] = s["oidc_config_url"].strip()
                if s["oidc_logout_uri"].strip():
                    oidc_obj["logout_uri"] = s["oidc_logout_uri"].strip()
                if s["oidc_post_logout_uri"].strip():
                    oidc_obj["post_logout_uri"] = s["oidc_post_logout_uri"].strip()
                out["oidc"] = oidc_obj
            return out, "client"

        # server authentication
        stype = s["server_type"]
        out_s: dict[str, Any] = {"name": s["name"].strip(), "type": stype}
        if stype == "token":
            ttype = s["token_type"]
            tok: dict[str, Any] = {"type": ttype}
            if ttype == "bearer":
                tok["token"] = s["token_value"]
            elif ttype == "header":
                tok["token"] = s["token_value"]
                tok["location"] = s["token_location"].strip()
            elif ttype == "basic":
                tok["username"] = s["token_username"].strip()
                raw_pw = s["token_password"]
                tok["password"] = raw_pw if is_base64(raw_pw) else base64.b64encode(raw_pw.encode()).decode()
            out_s["token"] = tok
        else:
            out_s["mtls"] = {
                "certificate": s["srv_mtls_cert"].strip(),
                "key": s["srv_mtls_key"].strip(),
            }
        return out_s, "server"

    if eff_cat == "authorization":
        claims = []
        for c in s.get("claims") or []:
            vals = [v.strip() for v in str(c.get("values_csv") or "").split(",") if v.strip()]
            if str(c.get("name") or "").strip() and vals:
                claims.append(
                    {
                        "name": str(c["name"]).strip(),
                        "value": vals,
                        "errorcode": int(c.get("errorcode") or 403),
                    }
                )
        return {"name": s["name"].strip(), "type": "jwt", "jwt": {"claims": claims}}, "jwt"

    if eff_cat == "rate_limit":
        return {
            "name": s["name"].strip(),
            "key": s["key"].strip(),
            "size": s["size"].strip(),
            "rate": s["rate"].strip(),
        }, "http_rate_limit"

    if eff_cat == "resolvers":
        return {
            "name": s["name"].strip(),
            "address": s["address"].strip(),
            "valid": s["valid"].strip(),
            "ipv4": bool(s["ipv4"]),
            "ipv6": bool(s["ipv6"]),
            "timeout": s["timeout"].strip() or "30s",
        }, "dns_resolver"

    if eff_cat == "waf":
        if s["subtype"] == "log_profile":
            return {
                "type": "app_protect",
                "app_protect": {
                    "name": s["lp_name"].strip(),
                    "format": s["lp_format"],
                    "type": s["lp_type"],
                    "format_string": s["lp_format_string"],
                    "max_request_size": s["lp_max_req"].strip() or "any",
                    "max_message_size": s["lp_max_msg"].strip() or "5k",
                },
            }, "log_profile"

        versions_out = []
        for v in s.get("versions") or []:
            sot: dict[str, Any] = {"content": v.get("content", "")}
            if v.get("server_auth"):
                sot["authentication"] = [{"profile": v["server_auth"]}]
            versions_out.append(
                {
                    "tag": str(v.get("tag") or "").strip(),
                    "displayName": str(v.get("displayName") or "").strip(),
                    "description": str(v.get("description") or "").strip(),
                    "contents": sot,
                }
            )
        return {
            "type": "app_protect",
            "name": s["name"].strip(),
            "active_tag": s["active_tag"].strip(),
            "versions": versions_out,
        }, "policy"

    if eff_cat == "certificates":
        return {
            "type": s["asset_kind"],
            "name": s["cert_name"].strip(),
            "contents": {"content": s["cert_content"]},
        }, s["asset_kind"]

    # cache
    return {
        "name": s["cache_name"].strip(),
        "basepath": s["cache_basepath"].strip() or "/tmp",
        "size": s["cache_size"].strip() or "10m",
        "ttl": s["cache_ttl"].strip() or "10m",
        "max_size": s["cache_max_size"].strip(),
        "min_free": s["cache_min_free"].strip(),
    }, "http_cache"


def _populate_state_from_record(view_cat: str, s: dict[str, Any], rec: dict[str, Any]) -> None:
    s.clear()
    s.update(_default_state_for(view_cat))
    s["id"] = rec["id"]
    s["description"] = rec.get("description", "")
    s["effective_category"] = rec["category"]
    d = rec.get("data") or {}

    if rec["category"] == "authentication":
        s["subtype"] = rec.get("subtype") or "client"
        s["name"] = d.get("name", "")
        if s["subtype"] == "client":
            s["client_type"] = d.get("type", "jwt")
            if d.get("jwt"):
                j = d["jwt"]
                s["jwt_realm"] = j.get("realm", "")
                s["jwt_key"] = j.get("key", "")
                s["jwt_type"] = j.get("jwt_type", "signed")
                s["jwt_cachetime"] = int(j.get("cachetime") or 0)
                s["jwt_token_location"] = j.get("token_location", "")
            elif d.get("mtls"):
                m = d["mtls"]
                s["mtls_enabled"] = m.get("enabled", "on")
                s["mtls_client_cert"] = m.get("client_certificates", "")
                s["mtls_trusted_ca"] = m.get("trusted_ca_certificates", "")
                s["mtls_ocsp_enabled"] = (m.get("ocsp") or {}).get("enabled", "off")
                s["mtls_ocsp_responder"] = (m.get("ocsp") or {}).get("responder", "")
            elif d.get("oidc"):
                o = d["oidc"]
                s["oidc_issuer"] = o.get("issuer", "")
                s["oidc_client_id"] = o.get("client_id", "")
                s["oidc_client_secret"] = o.get("client_secret", "")
                s["oidc_config_url"] = o.get("config_url", "")
                s["oidc_redirect_uri"] = o.get("redirect_uri", "/oidc_callback")
                s["oidc_logout_uri"] = o.get("logout_uri", "")
                s["oidc_post_logout_uri"] = o.get("post_logout_uri", "")
                s["oidc_scope"] = o.get("scope", "openid")
                s["oidc_session_timeout"] = o.get("session_timeout", "8h")
                s["oidc_userinfo"] = bool(o.get("userinfo", False))
        else:
            s["server_type"] = d.get("type", "token")
            if d.get("token"):
                t = d["token"]
                s["token_type"] = t.get("type", "bearer")
                s["token_value"] = t.get("token", "")
                s["token_location"] = t.get("location", "")
                s["token_username"] = t.get("username", "")
                s["token_password"] = t.get("password", "")
            elif d.get("mtls"):
                s["srv_mtls_cert"] = d["mtls"].get("certificate", "")
                s["srv_mtls_key"] = d["mtls"].get("key", "")

    elif rec["category"] == "authorization":
        s["name"] = d.get("name", "")
        raw_claims = (d.get("jwt") or {}).get("claims") or []
        s["claims"] = [
            {
                "name": c.get("name", ""),
                "values_csv": ", ".join(c.get("value") or []),
                "errorcode": int(c.get("errorcode") or 403),
            }
            for c in raw_claims
        ] or [{"name": "roles", "values_csv": "admin", "errorcode": 403}]

    elif rec["category"] == "rate_limit":
        s.update(
            {
                "name": d.get("name", ""),
                "key": d.get("key", "$binary_remote_addr"),
                "size": d.get("size", "10m"),
                "rate": d.get("rate", "100r/s"),
            }
        )

    elif rec["category"] == "resolvers":
        s.update(
            {
                "name": d.get("name", ""),
                "address": d.get("address", ""),
                "valid": d.get("valid", ""),
                "ipv4": bool(d.get("ipv4", True)),
                "ipv6": bool(d.get("ipv6", False)),
                "timeout": d.get("timeout", "30s"),
            }
        )

    elif rec["category"] == "waf":
        s["subtype"] = rec.get("subtype") or "policy"
        if s["subtype"] == "log_profile":
            ap = d.get("app_protect") or {}
            s.update(
                {
                    "lp_name": ap.get("name", ""),
                    "lp_format": ap.get("format", "default"),
                    "lp_type": ap.get("type", "blocked"),
                    "lp_format_string": ap.get("format_string", ""),
                    "lp_max_req": ap.get("max_request_size", "any"),
                    "lp_max_msg": ap.get("max_message_size", "5k"),
                }
            )
        else:
            s["name"] = d.get("name", "")
            s["active_tag"] = d.get("active_tag", "")
            s["versions"] = [
                {
                    "tag": v.get("tag", ""),
                    "displayName": v.get("displayName", ""),
                    "description": v.get("description", ""),
                    "content": _decode_if_b64((v.get("contents") or {}).get("content", "")),
                    "server_auth": (
                        (v.get("contents") or {}).get("authentication", [{}])[0].get("profile", "")
                        if (v.get("contents") or {}).get("authentication")
                        else ""
                    ),
                }
                for v in (d.get("versions") or [])
            ]

    elif rec["category"] == "certificates":
        s["asset_kind"] = d.get("type", "certificate")
        s["cert_name"] = d.get("name", "")
        s["cert_content"] = _decode_if_b64((d.get("contents") or {}).get("content", ""))

    elif rec["category"] == "cache":
        s["asset_kind"] = "cache"
        s["cache_name"] = d.get("name", "")
        s["cache_basepath"] = d.get("basepath", "/tmp")
        s["cache_size"] = d.get("size", "10m")
        s["cache_ttl"] = d.get("ttl", "10m")
        s["cache_max_size"] = d.get("max_size", "")
        s["cache_min_free"] = d.get("min_free", "")


# ---------------------------------------------------------------------------
# Field Sub-Renderers
# ---------------------------------------------------------------------------


def _render_auth_fields(s: dict[str, Any], rebuild: Callable[[], None], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
        ui.toggle(
            {
                "client": "Client Authentication (.authentication.client[])",
                "server": "Upstream / SoT Auth (.authentication.server[])",
            },
            value=s["subtype"],
            on_change=lambda e: (s.update({"subtype": e.value}), rebuild(), refresh()),
        ).props("no-caps unelevated toggle-color=primary")

    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Profile Name * (alphanumeric, '-', '_')",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")

        if s["subtype"] == "client":
            ui.select(
                options={"jwt": "JWT (JWK / JWKS)", "mtls": "Mutual TLS (mTLS)", "oidc": "OpenID Connect (OIDC)"},
                label="Mechanism",
                value=s["client_type"],
                on_change=lambda e: (s.update({"client_type": e.value}), rebuild(), refresh()),
            ).props("outlined dense").classes("w-64")
        else:
            ui.select(
                options={"token": "Token / Basic / Header", "mtls": "Upstream Client mTLS"},
                label="Mechanism",
                value=s["server_type"],
                on_change=lambda e: (s.update({"server_type": e.value}), rebuild(), refresh()),
            ).props("outlined dense").classes("w-64")

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        if s["subtype"] == "client":
            if s["client_type"] == "jwt":
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Authentication Realm",
                        value=s["jwt_realm"],
                        on_change=lambda e: (s.update({"jwt_realm": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.select(
                        options=["signed", "encrypted", "nested"],
                        label="JWT Type",
                        value=s["jwt_type"],
                        on_change=lambda e: (s.update({"jwt_type": e.value}), refresh()),
                    ).props("outlined dense").classes("w-44")
                ui.input(
                    "JWKS URL or Inline JWK / Base64 Key *",
                    value=s["jwt_key"],
                    on_change=lambda e: (s.update({"jwt_key": e.value}), refresh()),
                ).props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-3"):
                    ui.number(
                        "JWKS Cache Time (seconds)",
                        min=0,
                        value=s["jwt_cachetime"],
                        on_change=lambda e: (s.update({"jwt_cachetime": int(e.value or 0)}), refresh()),
                    ).props("outlined dense").classes("w-52")
                    ui.input(
                        "Token Location Variable (optional)",
                        placeholder="$http_authorization or $cookie_auth",
                        value=s["jwt_token_location"],
                        on_change=lambda e: (s.update({"jwt_token_location": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")

            elif s["client_type"] == "mtls":
                with ui.row().classes("w-full gap-3"):
                    ui.select(
                        options=["on", "off", "optional", "optional_no_ca"],
                        label="Verification Mode",
                        value=s["mtls_enabled"],
                        on_change=lambda e: (s.update({"mtls_enabled": e.value}), refresh()),
                    ).props("outlined dense").classes("w-48")
                    ui.input(
                        "Client CA Certificate Object Name *",
                        value=s["mtls_client_cert"],
                        on_change=lambda e: (s.update({"mtls_client_cert": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Trusted CA Object Name",
                        value=s["mtls_trusted_ca"],
                        on_change=lambda e: (s.update({"mtls_trusted_ca": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                with ui.row().classes("w-full gap-3"):
                    ui.select(
                        options=["off", "on", "leaf"],
                        label="OCSP Validation",
                        value=s["mtls_ocsp_enabled"],
                        on_change=lambda e: (s.update({"mtls_ocsp_enabled": e.value}), refresh()),
                    ).props("outlined dense").classes("w-48")
                    ui.input(
                        "OCSP Responder URL",
                        value=s["mtls_ocsp_responder"],
                        on_change=lambda e: (s.update({"mtls_ocsp_responder": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")

            elif s["client_type"] == "oidc":
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "OIDC Issuer URL *",
                        value=s["oidc_issuer"],
                        on_change=lambda e: (s.update({"oidc_issuer": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Discovery Config URL (optional)",
                        value=s["oidc_config_url"],
                        on_change=lambda e: (s.update({"oidc_config_url": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Client ID *",
                        value=s["oidc_client_id"],
                        on_change=lambda e: (s.update({"oidc_client_id": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Client Secret *",
                        password=True,
                        password_toggle_button=True,
                        value=s["oidc_client_secret"],
                        on_change=lambda e: (s.update({"oidc_client_secret": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Scopes",
                        value=s["oidc_scope"],
                        on_change=lambda e: (s.update({"oidc_scope": e.value}), refresh()),
                    ).props("outlined dense").classes("w-52")
                with ui.row().classes("w-full gap-3 items-center"):
                    ui.input(
                        "Redirect URI",
                        value=s["oidc_redirect_uri"],
                        on_change=lambda e: (s.update({"oidc_redirect_uri": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Logout URI",
                        value=s["oidc_logout_uri"],
                        on_change=lambda e: (s.update({"oidc_logout_uri": e.value}), refresh()),
                    ).props("outlined dense").classes("w-40")
                    ui.input(
                        "Session Timeout",
                        value=s["oidc_session_timeout"],
                        on_change=lambda e: (s.update({"oidc_session_timeout": e.value}), refresh()),
                    ).props("outlined dense").classes("w-36")
                    ui.checkbox(
                        "Fetch UserInfo",
                        value=s["oidc_userinfo"],
                        on_change=lambda e: (s.update({"oidc_userinfo": bool(e.value)}), refresh()),
                    )
        else:
            if s["server_type"] == "token":
                ui.select(
                    options={"bearer": "Bearer Token", "header": "Custom HTTP Header", "basic": "HTTP Basic Auth"},
                    label="Token Format",
                    value=s["token_type"],
                    on_change=lambda e: (s.update({"token_type": e.value}), rebuild(), refresh()),
                ).props("outlined dense").classes("w-64")
                if s["token_type"] in ("bearer", "header"):
                    with ui.row().classes("w-full gap-3"):
                        if s["token_type"] == "header":
                            ui.input(
                                "Header Name *",
                                placeholder="X-API-Key",
                                value=s["token_location"],
                                on_change=lambda e: (s.update({"token_location": e.value}), refresh()),
                            ).props("outlined dense").classes("w-56")
                        ui.input(
                            "Secret Token Value *",
                            password=True,
                            password_toggle_button=True,
                            value=s["token_value"],
                            on_change=lambda e: (s.update({"token_value": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1")
                else:
                    with ui.row().classes("w-full gap-3"):
                        ui.input(
                            "Username *",
                            value=s["token_username"],
                            on_change=lambda e: (s.update({"token_username": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1")
                        ui.input(
                            "Password * (auto Base64-encoded)",
                            password=True,
                            password_toggle_button=True,
                            value=s["token_password"],
                            on_change=lambda e: (s.update({"token_password": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1")
            else:
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Client Certificate Name *",
                        value=s["srv_mtls_cert"],
                        on_change=lambda e: (s.update({"srv_mtls_cert": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")
                    ui.input(
                        "Client Key Name *",
                        value=s["srv_mtls_key"],
                        on_change=lambda e: (s.update({"srv_mtls_key": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1")


def _render_authz_fields(s: dict[str, Any], rebuild: Callable[[], None], refresh: Callable[[], None]) -> None:
    ui.input(
        "Authorization Profile Name *",
        value=s["name"],
        on_change=lambda e: (s.update({"name": e.value}), refresh()),
    ).props("outlined dense").classes("w-full")

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("JWT Claim Validation Rules (.jwt.claims[])").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
            ui.button(
                "Add Claim Rule",
                icon="add",
                on_click=lambda: (
                    s["claims"].append({"name": "scope", "values_csv": "read:api", "errorcode": 403}),
                    rebuild(),
                    refresh(),
                ),
            ).props("outline dense no-caps size=sm")

        for idx, claim in enumerate(s["claims"]):
            with ui.row().classes("w-full items-center gap-2"):
                ui.input(
                    "Claim Name",
                    placeholder="roles / sub / aud",
                    value=claim["name"],
                    on_change=lambda e, c=claim: (c.update({"name": e.value}), refresh()),
                ).props("outlined dense").classes("w-44")
                ui.input(
                    "Authorized Values / Regexes (comma-separated)",
                    placeholder="admin, ~^ops-.*",
                    value=claim["values_csv"],
                    on_change=lambda e, c=claim: (c.update({"values_csv": e.value}), refresh()),
                ).props("outlined dense").classes("flex-1")
                ui.select(
                    options=[401, 403],
                    label="Deny Code",
                    value=claim["errorcode"],
                    on_change=lambda e, c=claim: (c.update({"errorcode": int(e.value)}), refresh()),
                ).props("outlined dense").classes("w-28")
                if len(s["claims"]) > 1:
                    ui.button(
                        icon="remove_circle_outline",
                        on_click=lambda _, i=idx: (s["claims"].pop(i), rebuild(), refresh()),
                    ).props("flat dense round color=negative")


def _render_ratelimit_fields(s: dict[str, Any], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Rate Limit Zone Name *",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")
        ui.select(
            options=[
                "$binary_remote_addr",
                "$http_x_api_key",
                "$http_authorization",
                "$jwt_claim_sub",
                "$request_uri",
            ],
            label="Key Variable *",
            value=s["key"],
            new_value_mode="add-unique",
            on_change=lambda e: (s.update({"key": e.value or ""}), refresh()),
        ).props("outlined dense").classes("flex-1")

    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Shared Memory Zone Size (e.g. 10m)",
            value=s["size"],
            on_change=lambda e: (s.update({"size": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")
        ui.input(
            "Permitted Rate (e.g. 100r/s or 60r/m)",
            value=s["rate"],
            on_change=lambda e: (s.update({"rate": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")


def _render_resolver_fields(s: dict[str, Any], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Resolver Profile Name *",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")
        ui.input(
            "DNS Server IP or Hostname * (optional :port)",
            placeholder="8.8.8.8 or dns.corp.internal:53",
            value=s["address"],
            on_change=lambda e: (s.update({"address": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1")

    with ui.row().classes("w-full gap-3 items-center"):
        ui.input(
            "Cache TTL Override (valid)",
            placeholder="10s",
            value=s["valid"],
            on_change=lambda e: (s.update({"valid": e.value}), refresh()),
        ).props("outlined dense").classes("w-44")
        ui.input(
            "Resolution Timeout",
            placeholder="30s",
            value=s["timeout"],
            on_change=lambda e: (s.update({"timeout": e.value}), refresh()),
        ).props("outlined dense").classes("w-44")
        ui.checkbox(
            "IPv4 Lookup",
            value=s["ipv4"],
            on_change=lambda e: (s.update({"ipv4": bool(e.value)}), refresh()),
        )
        ui.checkbox(
            "IPv6 Lookup",
            value=s["ipv6"],
            on_change=lambda e: (s.update({"ipv6": bool(e.value)}), refresh()),
        )


def _render_waf_fields(
    s: dict[str, Any],
    server_auth_names: list[str],
    rebuild: Callable[[], None],
    refresh: Callable[[], None],
) -> None:
    ui.toggle(
        {
            "policy": "F5 WAF Policy (.http.policies[])",
            "log_profile": "v5.7 WAF Security Log Profile (.http.log_profiles[])",
        },
        value=s["subtype"],
        on_change=lambda e: (s.update({"subtype": e.value}), rebuild(), refresh()),
    ).props("no-caps unelevated toggle-color=primary")

    if s["subtype"] == "policy":
        with ui.row().classes("w-full gap-3"):
            ui.input(
                "WAF Policy Name * (must match policy.name in JSON)",
                value=s["name"],
                on_change=lambda e: (s.update({"name": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.input(
                "Active Version Tag *",
                placeholder="v1",
                value=s["active_tag"],
                on_change=lambda e: (s.update({"active_tag": e.value}), refresh()),
            ).props("outlined dense").classes("w-44")

        with ui.column().classes("w-full nd-subcard p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Policy Versions (.versions[])").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
                ui.button(
                    "Add Version",
                    icon="add",
                    on_click=lambda: (
                        s["versions"].append(
                            {
                                "tag": f"v{len(s['versions']) + 1}",
                                "displayName": f"Revision v{len(s['versions']) + 1}",
                                "description": "",
                                "content": SAMPLE_WAF_POLICY_JSON,
                                "server_auth": "",
                            }
                        ),
                        rebuild(),
                        refresh(),
                    ),
                ).props("outline dense no-caps size=sm")

            auth_opts = {"": "(None - Public / Inline)"} | {a: a for a in server_auth_names}
            for idx, ver in enumerate(s["versions"]):
                with ui.column().classes("w-full border border-slate-500/20 rounded-lg p-3 gap-2"):
                    with ui.row().classes("w-full items-center gap-2"):
                        ui.input(
                            "Version Tag *",
                            value=ver["tag"],
                            on_change=lambda e, v=ver: (v.update({"tag": e.value}), refresh()),
                        ).props("outlined dense").classes("w-32")
                        ui.input(
                            "Display Name",
                            value=ver["displayName"],
                            on_change=lambda e, v=ver: (v.update({"displayName": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1")
                        ui.select(
                            options=auth_opts,
                            label="SoT Server Auth",
                            value=ver.get("server_auth", ""),
                            on_change=lambda e, v=ver: (v.update({"server_auth": e.value or ""}), refresh()),
                        ).props("outlined dense").classes("w-48")
                        if len(s["versions"]) > 1:
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, i=idx: (s["versions"].pop(i), rebuild(), refresh()),
                            ).props("flat dense round color=negative")

                    ui.textarea(
                        "Inline WAF Policy JSON (auto Base64-encoded) OR Remote GitOps http(s):// URL *",
                        value=ver["content"],
                        on_change=lambda e, v=ver: (v.update({"content": e.value}), refresh()),
                    ).props("outlined dense rows=4").classes("w-full font-mono text-xs")
    else:
        with ui.row().classes("w-full gap-3"):
            ui.input(
                "WAF Log Profile Name *",
                value=s["lp_name"],
                on_change=lambda e: (s.update({"lp_name": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.select(
                options=["default", "grpc", "arcsight", "splunk", "user-defined"],
                label="Log Format",
                value=s["lp_format"],
                on_change=lambda e: (s.update({"lp_format": e.value}), rebuild(), refresh()),
            ).props("outlined dense").classes("w-44")
            ui.select(
                options=["blocked", "illegal", "all"],
                label="Logged Requests",
                value=s["lp_type"],
                on_change=lambda e: (s.update({"lp_type": e.value}), refresh()),
            ).props("outlined dense").classes("w-40")

        if s["lp_format"] == "user-defined":
            ui.input(
                "Custom Format String * (required for user-defined)",
                placeholder="%violation_details%",
                value=s["lp_format_string"],
                on_change=lambda e: (s.update({"lp_format_string": e.value}), refresh()),
            ).props("outlined dense").classes("w-full")

        with ui.row().classes("w-full gap-3"):
            ui.input(
                "Max Request Size",
                value=s["lp_max_req"],
                on_change=lambda e: (s.update({"lp_max_req": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.input(
                "Max Message Size",
                value=s["lp_max_msg"],
                on_change=lambda e: (s.update({"lp_max_msg": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")


def _render_cert_and_cache_fields(
    s: dict[str, Any],
    rebuild: Callable[[], None],
    refresh: Callable[[], None],
) -> None:
    def _switch_kind(e: Any) -> None:
        s["asset_kind"] = e.value
        s["effective_category"] = "cache" if e.value == "cache" else "certificates"
        s["id"] = ""
        rebuild()
        refresh()

    ui.toggle(
        {
            "certificate": "TLS Certificate (.certificates[])",
            "key": "TLS Private Key (.certificates[])",
            "cache": "HTTP Cache Zone (.http.cache[])",
        },
        value=s["asset_kind"],
        on_change=_switch_kind,
    ).props("no-caps unelevated toggle-color=primary")

    if s["asset_kind"] in ("certificate", "key"):
        ui.input(
            "Asset Name * (referenced in TLS listener or mTLS profile)",
            value=s["cert_name"],
            on_change=lambda e: (s.update({"cert_name": e.value}), refresh()),
        ).props("outlined dense").classes("w-full")
        ui.textarea(
            "PEM Contents (auto Base64-encoded) OR Remote GitOps http(s):// URL *",
            value=s["cert_content"],
            on_change=lambda e: (s.update({"cert_content": e.value}), refresh()),
        ).props("outlined dense rows=4").classes("w-full font-mono text-xs")
    else:
        with ui.row().classes("w-full gap-3"):
            ui.input(
                "Cache Profile Name *",
                value=s["cache_name"],
                on_change=lambda e: (s.update({"cache_name": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.input(
                "Disk Base Path",
                value=s["cache_basepath"],
                on_change=lambda e: (s.update({"cache_basepath": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
        with ui.row().classes("w-full gap-3"):
            ui.input(
                "Keys Zone Size",
                value=s["cache_size"],
                on_change=lambda e: (s.update({"cache_size": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.input(
                "Inactive TTL",
                value=s["cache_ttl"],
                on_change=lambda e: (s.update({"cache_ttl": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
            ui.input(
                "Max Disk Size",
                value=s["cache_max_size"],
                on_change=lambda e: (s.update({"cache_max_size": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1")
