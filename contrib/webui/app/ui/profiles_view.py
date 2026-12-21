"""Reusable Configuration Profiles SPA views backed by Redis."""

from __future__ import annotations

import base64
import json
from typing import Any, Callable

from nicegui import events, ui

from app.builder import fetch_sot_text, validate_reusable_profile
from app.cert_inspector import (
    build_synthetic_pem_certificate,
    build_synthetic_pem_private_key,
    get_tls_profile_expiry_status,
    inspect_pem_certificate,
    inspect_pem_private_key,
)
from app.github_sync import resync_entity_from_github
from app.njs_checker import check_njs_source
from app.schemas_v57 import is_base64
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    build_uuid_select_options,
    cm_theme,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_saved_redis_sidebar,
    select_opts_with_value,
)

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

SAMPLE_WAF_LOG_PROFILE_JSON = json.dumps(
    {
        "name": "sec_log_all",
        "filter": {"request_type": "blocked"},
        "content": {
            "format": "default",
            "format_string": "",
            "max_request_size": "any",
            "max_message_size": "5k",
            "list_delimiter": ",",
        },
    },
    indent=2,
)

SAMPLE_PEM_CERT = build_synthetic_pem_certificate(
    common_name="edge.example.com",
    organization="NGINX Declarative Studio",
    country="US",
    dns_sans=["edge.example.com", "api.example.com"],
)

SAMPLE_PEM_KEY = build_synthetic_pem_private_key("edge.example.com")

SAMPLE_NJS_CODE = (
    "function njsSetVariable(r) {\n"
    '    return "Variable_set_by_javascript - URI " + r.uri;\n'
    "}\n\n"
    "function njsSetContent(r) {\n"
    '    r.return(200, "Hello from NGINX JavaScript (njs)!\\n");\n'
    "}\n\n"
    "export default { njsSetVariable, njsSetContent };\n"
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
        "subtitle": "Paste JSON policies and log profiles directly or fetch them from a Source-of-Truth URL with Upstream/SoT authentication.",
        "icon": "shield",
    },
    "certificates": {
        "title": "TLS",
        "subtitle": "Reusable TLS certificates and private keys from pasted PEM or Source-of-Truth URLs.",
        "icon": "lock",
    },
    "cache": {
        "title": "Cache Profiles",
        "subtitle": "Reusable NGINX HTTP response cache zones attachable to API Gateways, HTTP servers, and locations.",
        "icon": "cached",
    },
    "logging": {
        "title": "Log Profiles",
        "subtitle": "Reusable Access & Error logging profiles (with optional custom log format) for HTTP, API Gateway, and Stream (TCP / UDP) servers.",
        "icon": "subject",
    },
    "njs": {
        "title": "NGINX JavaScript (njs) Profiles",
        "subtitle": "Reusable njs JavaScript modules (.declaration.http.njs_profiles[]) from inline code or GitOps Source-of-Truth URLs.",
        "icon": "code",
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
    saved_container: Any | None = None,
    *,
    embedded: bool = False,
    initial_record: dict[str, Any] | None = None,
    initial_missing_id: str = "",
    initial_missing_name: str = "",
    initial_subtype: str = "",
    on_profile_saved: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Render the selected reusable profile category editor and (when not embedded) its Redis sidebar."""
    meta = CATEGORY_META.get(category, CATEGORY_META["authentication"])

    if not embedded and saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    # Local mutable form state tailored per category
    state: dict[str, Any] = _default_state_for(category)
    view_mode: dict[str, bool] = {"open": embedded}
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {
        "mounted": False,
        "editor_container": None,
        "preview": None,
        "save_btn": None,
        "tls_header_status": None,
    }

    def _active_profile_name() -> str:
        eff_cat = state.get("effective_category", category)
        if eff_cat == "waf" and state.get("subtype") == "log_profile":
            return str(state.get("lp_name") or "").strip()
        if eff_cat == "certificates":
            return str(state.get("cert_name") or "").strip()
        if eff_cat == "cache":
            return str(state.get("cache_name") or "").strip()
        return str(state.get("name") or "").strip()

    def _set_active_profile_name(new_name: str) -> None:
        eff_cat = state.get("effective_category", category)
        if eff_cat == "waf" and state.get("subtype") == "log_profile":
            state["lp_name"] = new_name
        elif eff_cat == "certificates":
            state["cert_name"] = new_name
        elif eff_cat == "cache":
            state["cache_name"] = new_name
        else:
            state["name"] = new_name

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update({"mounted": False, "editor_container": None, "preview": None})
            return False
        if not shell_refs["mounted"]:
            right_pane.clear()
            with right_pane:
                if not embedded:
                    page_title_bar(
                        title=meta["title"],
                        subtitle=meta["subtitle"],
                        icon=meta["icon"],
                    )
                with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                    with ui.column().classes("flex-1 min-w-[320px] gap-4"):
                        shell_refs["editor_container"] = ui.column().classes("w-full gap-3")
                    with ui.column().classes("w-[380px] 2xl:w-[420px] max-xl:w-full shrink-0"):
                        shell_refs["preview"] = LiveJsonPanel(
                            title="Profile Declaration Snippet",
                            is_dark_getter=is_dark_getter,
                            register_editor=register_editor,
                            height_class="h-[460px]",
                        )
            shell_refs["mounted"] = True
        return True

    def _on_add() -> None:
        state.clear()
        state.update(_default_state_for(category))
        view_mode["open"] = True
        _rebuild_list()
        _rebuild_editor()
        _refresh_preview()

    def _compile_profile() -> tuple[str, str, str, dict[str, Any]]:
        """Return ``(effective_category, name, subtype, validated_dict)``."""
        eff_cat = state.get("effective_category", category)
        raw_data, subtype = _extract_data_and_subtype(eff_cat, state, store=store)
        prof_name, resolved_sub, clean_data = validate_reusable_profile(eff_cat, subtype, raw_data)
        return eff_cat, prof_name, resolved_sub, clean_data

    def _sync_tls_editor_validity() -> None:
        if state.get("effective_category", category) != "certificates":
            return
        err_msg = _evaluate_tls_profile_error(state)
        hdr_box = shell_refs.get("tls_header_status")
        if hdr_box is not None:
            hdr_box.clear()
            if err_msg:
                with hdr_box:
                    nd_badge(
                        "Invalid / Errored",
                        variant="red",
                        extra_classes="text-xs font-semibold nd-tls-invalid-badge",
                    )
        save_btn = shell_refs.get("save_btn")
        if save_btn is not None:
            if err_msg:
                save_btn.disable()
            else:
                save_btn.enable()

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        _sync_tls_editor_validity()
        preview: LiveJsonPanel = shell_refs["preview"]
        eff_cat = state.get("effective_category", category)
        ep = f"/api/v1/profiles/{eff_cat}/{state['id']}" if state.get("id") else ""
        if eff_cat == "certificates":
            tls_err = _evaluate_tls_profile_error(state)
            if tls_err:
                preview.update_preview(payload=None, error=tls_err, endpoint_url=ep)
                return
        if not _active_profile_name():
            preview.update_preview(
                payload={},
                error="Profile name is required — enter a name to validate and preview the v5.7 profile snippet.",
                endpoint_url=ep,
            )
            return
        try:
            _, _, _, clean_data = _compile_profile()
            preview.update_preview(payload=clean_data, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=ep)

    def _save_to_redis() -> None:
        if not _active_profile_name():
            ui.notify("Profile name is required.", type="negative")
            return
        try:
            eff_cat = state.get("effective_category", category)
            ui_meta: dict[str, Any] = {}
            if eff_cat == "waf" and state.get("subtype") == "log_profile":
                if state.get("lp_source_mode") == "url":
                    sot_url = str(state.get("lp_url") or "").strip()
                    if not sot_url.lower().startswith(("http://", "https://")):
                        raise ValueError("Source of Truth URL must start with http:// or https://")
                    if state.get("lp_fetch_on_save", True):
                        fetched = fetch_sot_text(
                            url=sot_url,
                            store=store,
                            server_auth_profile=str(state.get("lp_server_auth") or ""),
                        )
                        state["lp_json"] = fetched
                    ui_meta = {
                        "source_mode": "url",
                        "url": sot_url,
                        "server_auth_id": str(state.get("lp_server_auth") or "").strip(),
                        "fetch_on_save": bool(state.get("lp_fetch_on_save", True)),
                    }
                else:
                    ui_meta = {"source_mode": "inline", "raw_json": state.get("lp_json", "")}
            elif eff_cat == "waf":
                ver_auth_ids = [str(v.get("server_auth") or "").strip() for v in (state.get("versions") or [])]
                if any(ver_auth_ids):
                    ui_meta = {"version_auth_ids": ver_auth_ids}
            elif eff_cat == "certificates":
                asset_kind = str(state.get("asset_kind") or "certificate").strip().lower()
                if state.get("cert_source_mode") == "url":
                    sot_cert_url = str(state.get("cert_url") or "").strip()
                    if not sot_cert_url.lower().startswith(("http://", "https://")):
                        raise ValueError("TLS Source-of-Truth URL must start with http:// or https://")
                    cached_info = state.get("cert_fetched_info")
                    valid_field = "valid_key" if asset_kind == "key" else "valid_x509"
                    if not isinstance(cached_info, dict):
                        try:
                            fetched_pem = fetch_sot_text(
                                url=sot_cert_url,
                                store=store,
                                server_auth_profile=str(state.get("cert_server_auth") or ""),
                            )
                            cached_info = (
                                inspect_pem_private_key(fetched_pem)
                                if asset_kind == "key"
                                else inspect_pem_certificate(fetched_pem)
                            )
                        except Exception as fetch_exc:
                            cached_info = {
                                valid_field: False,
                                "error": f"Failed to fetch PEM from Source of Truth URL: {fetch_exc}",
                            }
                        state["cert_fetched_info"] = cached_info
                    if not cached_info.get(valid_field):
                        _rebuild_editor()
                        _refresh_preview()
                        ui.notify(
                            str(cached_info.get("error") or f"Fetched TLS {asset_kind} PEM is invalid."),
                            type="negative",
                        )
                        return
                    cert_auth_id = str(state.get("cert_server_auth") or "").strip()
                    if asset_kind == "certificate":
                        ui_meta = {"cert_info": cached_info, "server_auth_id": cert_auth_id}
                    else:
                        ui_meta = {"key_info": cached_info, "server_auth_id": cert_auth_id}
                else:
                    tls_err = _evaluate_tls_profile_error(state)
                    if tls_err:
                        _sync_tls_editor_validity()
                        _refresh_preview()
                        ui.notify(tls_err, type="negative")
                        return
                    if asset_kind == "certificate":
                        parsed_ci = inspect_pem_certificate(str(state.get("cert_pem") or ""))
                        ui_meta = {"cert_info": parsed_ci}
                    else:
                        parsed_ki = inspect_pem_private_key(str(state.get("cert_pem") or ""))
                        ui_meta = {"key_info": parsed_ki}
            elif eff_cat == "njs" and state.get("njs_source_mode") == "url":
                njs_auth_id = str(state.get("njs_server_auth") or "").strip()
                if njs_auth_id:
                    ui_meta = {"server_auth_id": njs_auth_id}

            eff_cat, prof_name, resolved_sub, clean_data = _compile_profile()
            target_prof_id = state.get("id") or state.get("_recreate_id") or None
            saved = store.save_profile(
                category=eff_cat,
                name=prof_name,
                data=clean_data,
                subtype=resolved_sub,
                description=state.get("description", ""),
                ui_meta=ui_meta,
                profile_id=target_prof_id,
            )
            state["id"] = saved["id"]
            state.pop("_recreate_id", None)
            ui.notify(f"Saved '{saved['name']}' to Redis ({eff_cat})", type="positive")
            _rebuild_list()
            _rebuild_editor()
            _refresh_preview()
            on_data_changed()
            if callable(on_profile_saved):
                on_profile_saved(saved)
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _delete_item(cat_key: str, pid: str) -> None:
        store.delete_profile(cat_key, pid)
        if state.get("id") == pid:
            state["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify("Profile deleted from Redis.", type="info")
        _rebuild_list()
        if view_mode["open"]:
            _rebuild_editor()
            _refresh_preview()
        on_data_changed()

    def _bulk_delete_items(pids: list[str]) -> None:
        deleted_set = set(pids)
        for pid in pids:
            store.delete_profile(category, pid)
        if state.get("id") in deleted_set:
            state["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify(f"Deleted {len(pids)} profile(s) from Redis.", type="info")
        _rebuild_list()
        if view_mode["open"]:
            _rebuild_editor()
            _refresh_preview()
        on_data_changed()

    def _resync_item(cat_key: str, pid: str) -> None:
        try:
            restored = resync_entity_from_github(
                store,
                entity_type="profile",
                entity_id=pid,
                category=cat_key,
            )
            ui.notify(f"Resynced profile '{restored['name']}' from GitHub.", type="positive")
            if view_mode["open"] and state.get("id") == pid:
                _populate_state_from_record(category, state, restored, store=store)
                _rebuild_list()
                _rebuild_editor()
                _refresh_preview()
            else:
                _rebuild_list()
            on_data_changed()
            if callable(on_profile_saved):
                on_profile_saved(restored)
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _load_item(rec: dict[str, Any]) -> None:
        _populate_state_from_record(category, state, rec, store=store)
        view_mode["open"] = True
        _rebuild_list()
        _rebuild_editor()
        _refresh_preview()

    def _clone_item(rec: dict[str, Any]) -> None:
        fresh = store.get_profile(rec["category"], rec["id"]) or rec
        _populate_state_from_record(category, state, fresh, store=store)
        existing_names = [it.get("name", "") for it in store.list_profiles(category)]
        state["id"] = ""
        _set_active_profile_name(
            next_clone_name(
                fresh.get("name", ""),
                existing_names=existing_names,
                counters=get_clone_counters(saved_container),
                counter_key=f"prof:{category}:{fresh['id']}",
            )
        )
        view_mode["open"] = True
        _rebuild_list()
        _rebuild_editor()
        _refresh_preview()

    def _rebuild_list() -> None:
        if embedded or saved_container is None:
            return
        try:
            items = store.list_profiles(category)
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle=meta["title"],
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip=f"Add a new {meta['title'].rstrip('s')}",
            )
            return

        def _compact_profile_type(rec: dict[str, Any]) -> str:
            cat_k = str(rec.get("category") or "")
            sub_k = str(rec.get("subtype") or "")
            dtype = str((rec.get("data") or {}).get("type") or "")
            if cat_k == "authentication":
                if sub_k == "client":
                    return dtype or "client"
                return f"sot · {dtype}" if dtype else "server"
            if cat_k == "authorization":
                return "jwt"
            if cat_k == "rate_limit":
                return "rate limit"
            if cat_k == "resolvers":
                return "resolver"
            if cat_k == "waf":
                return "log profile" if sub_k == "log_profile" else "waf policy"
            if cat_k == "certificates":
                return "key" if (dtype or sub_k) == "key" else "cert"
            if cat_k == "cache":
                return "cache"
            if cat_k == "logging":
                return "stream log" if sub_k == "stream" else "http log"
            if cat_k == "njs":
                raw_c = str(((rec.get("data") or {}).get("file") or {}).get("content") or "")
                return "njs · url" if raw_c.lower().startswith(("http://", "https://")) else "njs"
            return sub_k or cat_k

        def _tls_entry_status_icon(rec: dict[str, Any]) -> dict[str, str] | None:
            if rec.get("category") != "certificates":
                return None
            c_info = get_tls_profile_expiry_status(rec)
            if not c_info:
                return None
            exp_state = c_info.get("expiry_status")
            if exp_state == "expired":
                return {
                    "icon": "cancel",
                    "classes": "text-red-500 shrink-0 nd-cert-expired-icon",
                    "tooltip": f"Certificate expired ({c_info.get('not_after', '')})",
                }
            if exp_state == "expiring_soon":
                days_rem = c_info.get("days_remaining", 0)
                return {
                    "icon": "error",
                    "classes": "text-amber-500 shrink-0 nd-cert-expiring-icon",
                    "tooltip": f"Certificate expires in {days_rem} day(s) ({c_info.get('not_after', '')})",
                }
            return None

        gh_configured = store.has_github_profiles()
        gh_enabled = store.is_github_enabled()
        entries: list[dict[str, Any]] = []
        for item in items:
            item_dtype = str((item.get("data") or {}).get("type") or item.get("subtype") or "")
            gs = item.get("git_sync") if (gh_configured and isinstance(item.get("git_sync"), dict)) else None
            has_remote_baseline = bool(gs and not gs.get("pending_push") and (gs.get("path") or gs.get("baseline")))
            entries.append(
                {
                    "id": item["id"],
                    "title": item["name"],
                    "subtitle": item.get("description") or "",
                    "type_badge": _compact_profile_type(item),
                    "type_variant": "sky",
                    "is_selected": view_mode["open"] and item["id"] == state.get("id"),
                    "status_icon": _tls_entry_status_icon(item),
                    "is_git_updated": bool(gs and gs.get("updated")),
                    "is_git_pending_push": bool(gs and gs.get("pending_push")),
                    "git_repo_label": f"{gs.get('repo_full_name', 'GitHub')}@{gs.get('branch', 'main')}" if gs else "",
                    "on_resync": (lambda ck=item["category"], pid=item["id"]: _resync_item(ck, pid))
                    if (gh_enabled and has_remote_baseline)
                    else None,
                    "filter_tag": ("key" if item_dtype == "key" else "certificate")
                    if item.get("category") == "certificates"
                    else "",
                    "on_select": lambda r=item: _load_item(r),
                    "on_clone": lambda r=item: _clone_item(r),
                    "clone_tooltip": "Clone Profile",
                    "copy_endpoint": f"/api/v1/profiles/{item['category']}/{item['id']}",
                    "delete_kind_label": "Profile",
                    "on_delete": lambda ck=item["category"], pid=item["id"]: _delete_item(ck, pid),
                }
            )

        tls_filter_opts = (
            {
                "all": "All entries",
                "certificate": "Certificates only",
                "key": "Keys only",
            }
            if category == "certificates"
            else None
        )
        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle=f"{meta['title']} — select or click Add",
            entries=entries,
            empty_message=f"No {meta['title'].lower()} stored in Redis yet. Click Add above to create one.",
            on_add=_on_add,
            add_tooltip=f"Add a new {meta['title'].rstrip('s')}",
            filter_options=tls_filter_opts,
            filter_tooltip=(
                "Select whether search runs across all TLS entries, certificates only, or keys only."
                if category == "certificates"
                else ""
            ),
            on_bulk_delete=_bulk_delete_items,
        )

    def _rebuild_editor() -> None:
        if not _ensure_right_pane() or shell_refs["editor_container"] is None:
            return
        editor_container = shell_refs["editor_container"]
        editor_container.clear()
        cur_prof_rec = (
            store.get_profile(state.get("effective_category", category), state["id"])
            if state.get("id")
            else None
        )
        with editor_container:
            if cur_prof_rec:
                render_git_origin_banner(
                    cur_prof_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "Profile",
                    cur_prof_rec.get("name", ""),
                    lambda ck=cur_prof_rec["category"], pid=cur_prof_rec["id"]: _resync_item(ck, pid),
                    can_resync=store.is_github_enabled(),
                )
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label("Edit Profile" if state.get("id") else "Create Profile").classes("text-base font-semibold")
                        if category == "certificates":
                            shell_refs["tls_header_status"] = ui.row().classes("items-center")
                    if state.get("id"):
                        nd_badge(f"ID: {state['id']}", variant="emerald", extra_classes="font-mono text-xs")

                if category == "authentication":
                    _render_auth_fields(state, _rebuild_editor, _refresh_preview)
                elif category == "authorization":
                    _render_authz_fields(state, _rebuild_editor, _refresh_preview)
                elif category == "rate_limit":
                    _render_ratelimit_fields(state, _refresh_preview)
                elif category == "resolvers":
                    _render_resolver_fields(state, _refresh_preview)
                elif category == "waf":
                    server_auth_recs = [
                        p
                        for p in store.list_profiles("authentication")
                        if p.get("subtype") == "server"
                    ]
                    _render_waf_fields(state, store, server_auth_recs, _rebuild_editor, _refresh_preview)
                elif category == "certificates":
                    server_auth_recs = [
                        p
                        for p in store.list_profiles("authentication")
                        if p.get("subtype") == "server"
                    ]
                    _render_tls_fields(state, store, server_auth_recs, _rebuild_editor, _refresh_preview)
                elif category == "cache":
                    _render_cache_fields(state, _refresh_preview)
                elif category == "logging":
                    _render_logging_fields(state, _rebuild_editor, _refresh_preview)
                elif category == "njs":
                    server_auth_recs = [
                        p
                        for p in store.list_profiles("authentication")
                        if p.get("subtype") == "server"
                    ]
                    _render_njs_fields(
                        state,
                        store,
                        server_auth_recs,
                        is_dark_getter,
                        register_editor,
                        _rebuild_editor,
                        _refresh_preview,
                    )

                ui.input(
                    "Description / Notes (stored in Redis metadata)",
                    value=state.get("description", ""),
                    on_change=lambda e: state.update({"description": e.value}),
                ).props("outlined dense").classes("w-full").tooltip(
                    "Optional human-readable notes saved alongside this profile in Redis (e.g. Corporate Okta JWT verifier for /v1 APIs)."
                )

                with ui.row().classes("w-full items-center justify-end gap-2"):
                    save_btn = ui.button(
                        "Update Profile in Redis" if state.get("id") else "Save Profile to Redis",
                        icon="save",
                        on_click=_save_to_redis,
                    ).props("unelevated no-caps color=primary")
                    shell_refs["save_btn"] = save_btn
                _sync_tls_editor_validity()

    if embedded:
        if initial_record is not None:
            _populate_state_from_record(category, state, initial_record, store=store)
        else:
            if initial_missing_id.strip():
                state["_recreate_id"] = initial_missing_id.strip()
            if initial_subtype:
                if category == "certificates":
                    state["asset_kind"] = "key" if initial_subtype == "key" else "certificate"
                elif category == "logging":
                    state["log_scope"] = "stream" if initial_subtype == "stream" else "http"
                else:
                    state["subtype"] = initial_subtype
            if initial_missing_name:
                _set_active_profile_name(initial_missing_name)
        _rebuild_editor()
        _refresh_preview()
    else:
        _rebuild_list()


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
            "name": "",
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
            "name": "",
            "claims": [
                {"name": "roles", "values_csv": "admin, platform-ops", "errorcode": 403},
            ],
        }
    if category == "rate_limit":
        return {
            "id": "",
            "description": "",
            "effective_category": "rate_limit",
            "name": "",
            "key": "$binary_remote_addr",
            "size": "10m",
            "rate": "100r/s",
        }
    if category == "resolvers":
        return {
            "id": "",
            "description": "",
            "effective_category": "resolvers",
            "name": "",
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
            "name": "",
            "active_tag": "v1",
            "versions": [
                {
                    "tag": "v1",
                    "displayName": "Baseline Blocking v1",
                    "description": "Default F5 WAF blocking policy",
                    "source_mode": "inline",
                    "content": SAMPLE_WAF_POLICY_JSON,
                    "url": "https://gitops.example.com/waf/strict_api_waf.json",
                    "server_auth": "",
                }
            ],
            "lp_name": "",
            "lp_source_mode": "inline",
            "lp_json": SAMPLE_WAF_LOG_PROFILE_JSON,
            "lp_url": "https://gitops.example.com/waf/sec_log_all.json",
            "lp_server_auth": "",
            "lp_fetch_on_save": True,
        }
    if category == "cache":
        return {
            "id": "",
            "description": "",
            "effective_category": "cache",
            "cache_name": "",
            "cache_basepath": "/var/cache/nginx",
            "cache_size": "20m",
            "cache_ttl": "10m",
            "cache_max_size": "1g",
            "cache_min_free": "",
        }
    if category == "logging":
        return {
            "id": "",
            "description": "",
            "effective_category": "logging",
            "name": "",
            "log_scope": "http",
            "access_enabled": True,
            "access_destination": "/var/log/nginx/access.log",
            "format_mode": "builtin",
            "builtin_format": "combined",
            "custom_format_name": "custom_telemetry",
            "custom_format_escape": "default",
            "custom_format_string": '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent',
            "access_condition": "",
            "error_enabled": True,
            "error_destination": "/var/log/nginx/error.log",
            "error_level": "info",
        }
    if category == "njs":
        return {
            "id": "",
            "description": "",
            "effective_category": "njs",
            "name": "",
            "njs_source_mode": "inline",
            "njs_code": SAMPLE_NJS_CODE,
            "njs_url": "https://gitops.example.com/njs/edge_handlers.js",
            "njs_server_auth": "",
            "njs_disassemble": False,
            "njs_test_expr": "",
            "njs_check_result": None,
        }
    # TLS certificates & keys
    return {
        "id": "",
        "description": "",
        "effective_category": "certificates",
        "asset_kind": "certificate",
        "cert_name": "",
        "cert_source_mode": "inline",
        "cert_pem": SAMPLE_PEM_CERT,
        "cert_url": "https://gitops.example.com/certs/edge.crt",
        "cert_server_auth": "",
        "cert_fetched_info": None,
    }


def _resolve_server_auth_name(store: RedisStore | None, ref: str) -> str:
    clean = (ref or "").strip()
    if not clean:
        return ""
    if store is not None:
        rec = store.resolve_profile("authentication", clean, subtype="server")
        if rec:
            return str(rec["name"])
    return clean


def _extract_data_and_subtype(
    eff_cat: str,
    s: dict[str, Any],
    store: RedisStore | None = None,
) -> tuple[dict[str, Any], str]:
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
                "name": s["lp_name"].strip(),
                "raw_json": s["lp_json"],
            }, "log_profile"

        versions_out = []
        for v in s.get("versions") or []:
            mode = v.get("source_mode", "inline")
            resolved_v_auth = _resolve_server_auth_name(store, str(v.get("server_auth") or ""))
            if mode == "url":
                raw_url = str(v.get("url") or "").strip()
                if not raw_url.lower().startswith(("http://", "https://")):
                    raise ValueError(f"Version '{v.get('tag', '')}' Source-of-Truth URL must start with http:// or https://")
                sot: dict[str, Any] = {"content": raw_url}
                if resolved_v_auth:
                    sot["authentication"] = [{"profile": resolved_v_auth}]
            else:
                raw_inline = str(v.get("content") or "").strip()
                # Also handle if user pasted a URL directly while in inline mode
                sot = {"content": raw_inline}
                if raw_inline.lower().startswith(("http://", "https://")) and resolved_v_auth:
                    sot["authentication"] = [{"profile": resolved_v_auth}]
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

    if eff_cat == "cache":
        return {
            "name": s["cache_name"].strip(),
            "basepath": s["cache_basepath"].strip() or "/tmp",
            "size": s["cache_size"].strip() or "10m",
            "ttl": s["cache_ttl"].strip() or "10m",
            "max_size": s["cache_max_size"].strip(),
            "min_free": s["cache_min_free"].strip(),
        }, "http_cache"

    if eff_cat == "logging":
        scope = str(s.get("log_scope") or "http").strip().lower()
        log_obj: dict[str, Any] = {}
        if s.get("access_enabled"):
            fmt_name = (
                str(s.get("custom_format_name") or "").strip()
                if s.get("format_mode") == "custom"
                else str(s.get("builtin_format") or ("stream-main" if scope == "stream" else "combined")).strip()
            )
            acc_obj: dict[str, Any] = {
                "destination": str(s.get("access_destination") or "").strip(),
                "format": fmt_name,
            }
            cond = str(s.get("access_condition") or "").strip()
            if cond:
                acc_obj["condition"] = cond
            log_obj["access"] = acc_obj
        if s.get("error_enabled"):
            log_obj["error"] = {
                "destination": str(s.get("error_destination") or "").strip(),
                "level": str(s.get("error_level") or "info").strip() or "info",
            }
        out_log: dict[str, Any] = {
            "name": str(s.get("name") or "").strip(),
            "scope": scope,
            "log": log_obj,
        }
        if s.get("access_enabled") and s.get("format_mode") == "custom":
            out_log["logformat"] = {
                "name": str(s.get("custom_format_name") or "").strip(),
                "escape": str(s.get("custom_format_escape") or "default").strip(),
                "format": str(s.get("custom_format_string") or "").strip(),
            }
        return out_log, scope

    if eff_cat == "njs":
        mode = s.get("njs_source_mode", "inline")
        resolved_njs_auth = _resolve_server_auth_name(store, str(s.get("njs_server_auth") or ""))
        if mode == "url":
            njs_url = str(s.get("njs_url") or "").strip()
            if not njs_url.lower().startswith(("http://", "https://")):
                raise ValueError("njs Source-of-Truth URL must start with http:// or https://")
            file_sot: dict[str, Any] = {"content": njs_url}
            if resolved_njs_auth:
                file_sot["authentication"] = [{"profile": resolved_njs_auth}]
        else:
            raw_code = str(s.get("njs_code") or "").strip()
            if not raw_code:
                raise ValueError("JavaScript code cannot be empty.")
            file_sot = {"content": raw_code}
            if raw_code.lower().startswith(("http://", "https://")) and resolved_njs_auth:
                file_sot["authentication"] = [{"profile": resolved_njs_auth}]
        return {
            "name": str(s.get("name") or "").strip(),
            "file": file_sot,
        }, "njs"

    # TLS certificates & private keys
    mode = s.get("cert_source_mode", "inline")
    resolved_cert_auth = _resolve_server_auth_name(store, str(s.get("cert_server_auth") or ""))
    if mode == "url":
        c_url = str(s.get("cert_url") or "").strip()
        if not c_url.lower().startswith(("http://", "https://")):
            raise ValueError("TLS Source-of-Truth URL must start with http:// or https://")
        cert_sot: dict[str, Any] = {"content": c_url}
        if resolved_cert_auth:
            cert_sot["authentication"] = [{"profile": resolved_cert_auth}]
    else:
        raw_pem = str(s.get("cert_pem") or "").strip()
        if not raw_pem:
            raise ValueError("PEM content cannot be empty.")
        cert_sot = {"content": raw_pem}
        if raw_pem.lower().startswith(("http://", "https://")) and resolved_cert_auth:
            cert_sot["authentication"] = [{"profile": resolved_cert_auth}]
    return {
        "type": s["asset_kind"],
        "name": s["cert_name"].strip(),
        "contents": cert_sot,
    }, s["asset_kind"]


def _populate_state_from_record(
    view_cat: str,
    s: dict[str, Any],
    rec: dict[str, Any],
    store: RedisStore | None = None,
) -> None:
    s.clear()
    s.update(_default_state_for(view_cat))
    s["id"] = rec["id"]
    s["description"] = rec.get("description", "")
    s["effective_category"] = rec["category"]
    d = rec.get("data") or {}
    rec_meta = rec.get("ui_meta") or {}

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
                cc_rec = (
                    store.get_profile("certificates", str(rec_meta.get("mtls_client_cert_id") or ""))
                    if store and rec_meta.get("mtls_client_cert_id")
                    else None
                )
                tca_rec = (
                    store.get_profile("certificates", str(rec_meta.get("mtls_trusted_ca_id") or ""))
                    if store and rec_meta.get("mtls_trusted_ca_id")
                    else None
                )
                s["mtls_enabled"] = m.get("enabled", "on")
                s["mtls_client_cert"] = cc_rec["name"] if cc_rec else m.get("client_certificates", "")
                s["mtls_trusted_ca"] = tca_rec["name"] if tca_rec else m.get("trusted_ca_certificates", "")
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
                sc_rec = (
                    store.get_profile("certificates", str(rec_meta.get("srv_mtls_cert_id") or ""))
                    if store and rec_meta.get("srv_mtls_cert_id")
                    else None
                )
                sk_rec = (
                    store.get_profile("certificates", str(rec_meta.get("srv_mtls_key_id") or ""))
                    if store and rec_meta.get("srv_mtls_key_id")
                    else None
                )
                s["srv_mtls_cert"] = sc_rec["name"] if sc_rec else d["mtls"].get("certificate", "")
                s["srv_mtls_key"] = sk_rec["name"] if sk_rec else d["mtls"].get("key", "")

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
        ui_meta = rec.get("ui_meta") or {}
        if s["subtype"] == "log_profile":
            ap = d.get("app_protect") or {}
            reconstructed_json = ui_meta.get("raw_json") or json.dumps(
                {
                    "name": ap.get("name", ""),
                    "filter": {"request_type": ap.get("type", "blocked")},
                    "content": {
                        "format": ap.get("format", "default"),
                        "format_string": ap.get("format_string", ""),
                        "max_request_size": ap.get("max_request_size", "any"),
                        "max_message_size": ap.get("max_message_size", "5k"),
                        "list_delimiter": ap.get("list_delimiter", ","),
                    },
                },
                indent=2,
            )
            s.update(
                {
                    "lp_name": ap.get("name", ""),
                    "lp_source_mode": ui_meta.get("source_mode", "inline"),
                    "lp_json": reconstructed_json,
                    "lp_url": ui_meta.get("url", "https://gitops.example.com/waf/sec_log_all.json"),
                    "lp_server_auth": ui_meta.get("server_auth_id") or ui_meta.get("server_auth") or "",
                    "lp_fetch_on_save": bool(ui_meta.get("fetch_on_save", True)),
                }
            )
        else:
            s["name"] = d.get("name", "")
            s["active_tag"] = d.get("active_tag", "")
            ver_auth_ids = ui_meta.get("version_auth_ids") or []
            loaded_versions = []
            for idx, v in enumerate(d.get("versions") or []):
                raw_c = (v.get("contents") or {}).get("content", "")
                s_auth = (
                    str(ver_auth_ids[idx])
                    if idx < len(ver_auth_ids) and ver_auth_ids[idx]
                    else (
                        (v.get("contents") or {}).get("authentication", [{}])[0].get("profile", "")
                        if (v.get("contents") or {}).get("authentication")
                        else ""
                    )
                )
                is_remote = raw_c.lower().startswith(("http://", "https://"))
                loaded_versions.append(
                    {
                        "tag": v.get("tag", ""),
                        "displayName": v.get("displayName", ""),
                        "description": v.get("description", ""),
                        "source_mode": "url" if is_remote else "inline",
                        "content": SAMPLE_WAF_POLICY_JSON if is_remote else _decode_if_b64(raw_c),
                        "url": raw_c if is_remote else "https://gitops.example.com/waf/strict_api_waf.json",
                        "server_auth": s_auth,
                    }
                )
            s["versions"] = loaded_versions

    elif rec["category"] == "certificates":
        s["asset_kind"] = d.get("type", "certificate")
        s["cert_name"] = d.get("name", "")
        raw_cert_c = (d.get("contents") or {}).get("content", "")
        meta_rec = rec.get("ui_meta") or {}
        cert_auth = str(meta_rec.get("server_auth_id") or "").strip() or (
            (d.get("contents") or {}).get("authentication", [{}])[0].get("profile", "")
            if (d.get("contents") or {}).get("authentication")
            else ""
        )
        is_remote_cert = raw_cert_c.lower().startswith(("http://", "https://"))
        s["cert_source_mode"] = "url" if is_remote_cert else "inline"
        s["cert_pem"] = (
            (SAMPLE_PEM_CERT if s["asset_kind"] == "certificate" else SAMPLE_PEM_KEY)
            if is_remote_cert
            else _decode_if_b64(raw_cert_c)
        )
        s["cert_url"] = raw_cert_c if is_remote_cert else "https://gitops.example.com/certs/edge.crt"
        s["cert_server_auth"] = cert_auth
        s["cert_fetched_info"] = (
            (meta_rec.get("key_info") if s["asset_kind"] == "key" else meta_rec.get("cert_info"))
            if is_remote_cert
            else None
        )

    elif rec["category"] == "cache":
        s.update(
            {
                "cache_name": d.get("name", ""),
                "cache_basepath": d.get("basepath", "/tmp"),
                "cache_size": d.get("size", "10m"),
                "cache_ttl": d.get("ttl", "10m"),
                "cache_max_size": d.get("max_size", ""),
                "cache_min_free": d.get("min_free", ""),
            }
        )

    elif rec["category"] == "logging":
        scope = str(rec.get("subtype") or d.get("scope") or "http").strip().lower()
        log_d = d.get("log") or {}
        acc_d = log_d.get("access") or {}
        err_d = log_d.get("error") or {}
        lf_d = d.get("logformat") or {}
        has_custom_lf = bool(lf_d.get("name") and lf_d.get("format"))
        default_builtin = "stream-main" if scope == "stream" else "combined"
        s.update(
            {
                "name": d.get("name", ""),
                "log_scope": scope if scope in ("http", "stream") else "http",
                "access_enabled": bool(acc_d),
                "access_destination": acc_d.get("destination", "/var/log/nginx/access.log"),
                "format_mode": "custom" if has_custom_lf else "builtin",
                "builtin_format": default_builtin if has_custom_lf else (acc_d.get("format") or default_builtin),
                "custom_format_name": lf_d.get("name", "custom_telemetry"),
                "custom_format_escape": lf_d.get("escape", "default"),
                "custom_format_string": lf_d.get(
                    "format",
                    "$remote_addr [$time_local] $protocol $status $bytes_sent $bytes_received $session_time"
                    if scope == "stream"
                    else '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent',
                ),
                "access_condition": acc_d.get("condition", ""),
                "error_enabled": bool(err_d),
                "error_destination": err_d.get("destination", "/var/log/nginx/error.log"),
                "error_level": err_d.get("level", "info"),
            }
        )

    elif rec["category"] == "njs":
        s["name"] = d.get("name", "")
        file_d = d.get("file") or {}
        raw_njs_c = str(file_d.get("content") or "")
        njs_meta = rec.get("ui_meta") or {}
        njs_auth = str(njs_meta.get("server_auth_id") or "").strip() or (
            file_d["authentication"][0].get("profile", "")
            if file_d.get("authentication")
            else ""
        )
        is_remote_njs = raw_njs_c.lower().startswith(("http://", "https://"))
        s["njs_source_mode"] = "url" if is_remote_njs else "inline"
        s["njs_code"] = SAMPLE_NJS_CODE if is_remote_njs else _decode_if_b64(raw_njs_c)
        s["njs_url"] = raw_njs_c if is_remote_njs else "https://gitops.example.com/njs/edge_handlers.js"
        s["njs_server_auth"] = njs_auth


# ---------------------------------------------------------------------------
# Field Sub-Renderers
# ---------------------------------------------------------------------------


def _render_auth_fields(s: dict[str, Any], rebuild: Callable[[], None], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
        ui.toggle(
            {
                "client": "Client Authentication",
                "server": "Upstream / SoT Auth",
            },
            value=s["subtype"],
            on_change=lambda e: (s.update({"subtype": e.value}), rebuild(), refresh()),
        ).props("no-caps unelevated toggle-color=primary").tooltip(
            "Client Auth validates incoming API/web callers (JWT, mTLS, OIDC). Upstream / SoT Auth authenticates NGINX or GitOps fetches to backend/remote servers."
        )

    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Profile Name * (alphanumeric, '-', '_')",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Unique authentication profile identifier referenced in deployments (e.g. corp_jwt_auth or gitops_bearer)."
        )

        if s["subtype"] == "client":
            ui.select(
                options={"jwt": "JWT (JWK / JWKS)", "mtls": "Mutual TLS (mTLS)", "oidc": "OpenID Connect (OIDC)"},
                label="Mechanism",
                value=s["client_type"],
                on_change=lambda e: (s.update({"client_type": e.value}), rebuild(), refresh()),
            ).props("outlined dense").classes("w-64").tooltip(
                "Client authentication method: stateless JWT verification, Mutual TLS client certificates, or browser-based OpenID Connect."
            )
        else:
            ui.select(
                options={"token": "Token / Basic / Header", "mtls": "Upstream Client mTLS"},
                label="Mechanism",
                value=s["server_type"],
                on_change=lambda e: (s.update({"server_type": e.value}), rebuild(), refresh()),
            ).props("outlined dense").classes("w-64").tooltip(
                "Credential mechanism presented to upstreams or Source-of-Truth URLs: HTTP token/header/Basic auth or mTLS certificate pair."
            )

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        if s["subtype"] == "client":
            if s["client_type"] == "jwt":
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Authentication Realm",
                        value=s["jwt_realm"],
                        on_change=lambda e: (s.update({"jwt_realm": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Realm string returned in the WWW-Authenticate response header on HTTP 401 challenges (e.g. API Gateway Realm)."
                    )
                    ui.select(
                        options=["signed", "encrypted", "nested"],
                        label="JWT Type",
                        value=s["jwt_type"],
                        on_change=lambda e: (s.update({"jwt_type": e.value}), refresh()),
                    ).props("outlined dense").classes("w-44").tooltip(
                        "Token structure expected by NGINX Plus: 'signed' (JWS), 'encrypted' (JWE), or 'nested' (JWS inside JWE)."
                    )
                ui.input(
                    "JWKS URL or Inline JWK / Base64 Key *",
                    value=s["jwt_key"],
                    on_change=lambda e: (s.update({"jwt_key": e.value}), refresh()),
                ).props("outlined dense").classes("w-full").tooltip(
                    "HTTPS JWKS endpoint URL or inline/Base64 JWK set used to verify signatures (e.g. https://idp.example.com/.well-known/jwks.json)."
                )
                with ui.row().classes("w-full gap-3"):
                    ui.number(
                        "JWKS Cache Time (seconds)",
                        min=0,
                        value=s["jwt_cachetime"],
                        on_change=lambda e: (s.update({"jwt_cachetime": int(e.value or 0)}), refresh()),
                    ).props("outlined dense").classes("w-52").tooltip(
                        "Time in seconds NGINX caches remote JWKS keys in memory before refreshing (e.g. 300; set 0 to disable caching)."
                    )
                    ui.input(
                        "Token Location Variable (optional)",
                        placeholder="$http_authorization or $cookie_auth",
                        value=s["jwt_token_location"],
                        on_change=lambda e: (s.update({"jwt_token_location": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional NGINX variable holding the JWT; leave empty or '$http_authorization' for Bearer header (e.g. $cookie_auth_token, $arg_jwt)."
                    )

            elif s["client_type"] == "mtls":
                with ui.row().classes("w-full gap-3"):
                    ui.select(
                        options=["on", "off", "optional", "optional_no_ca"],
                        label="Verification Mode",
                        value=s["mtls_enabled"],
                        on_change=lambda e: (s.update({"mtls_enabled": e.value}), refresh()),
                    ).props("outlined dense").classes("w-48").tooltip(
                        "NGINX ssl_verify_client directive: 'on' (require valid client cert), 'optional', 'optional_no_ca', or 'off'."
                    )
                    ui.input(
                        "Client CA Certificate Object Name *",
                        value=s["mtls_client_cert"],
                        on_change=lambda e: (s.update({"mtls_client_cert": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Name of a TLS Certificate profile containing the CA bundle used to verify client certs (e.g. client_ca_bundle)."
                    )
                    ui.input(
                        "Trusted CA Object Name",
                        value=s["mtls_trusted_ca"],
                        on_change=lambda e: (s.update({"mtls_trusted_ca": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional TLS Certificate profile name for intermediate/root chain verification via ssl_trusted_certificate (e.g. corp_root_ca)."
                    )
                with ui.row().classes("w-full gap-3"):
                    ui.select(
                        options=["off", "on", "leaf"],
                        label="OCSP Validation",
                        value=s["mtls_ocsp_enabled"],
                        on_change=lambda e: (s.update({"mtls_ocsp_enabled": e.value}), refresh()),
                    ).props("outlined dense").classes("w-48").tooltip(
                        "Enable Online Certificate Status Protocol revocation checks: 'off', 'on' (entire chain), or 'leaf' (client cert only)."
                    )
                    ui.input(
                        "OCSP Responder URL",
                        value=s["mtls_ocsp_responder"],
                        on_change=lambda e: (s.update({"mtls_ocsp_responder": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional override URL for the OCSP responder service (e.g. http://ocsp.internal.example.com:8080)."
                    )

            elif s["client_type"] == "oidc":
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "OIDC Issuer URL *",
                        value=s["oidc_issuer"],
                        on_change=lambda e: (s.update({"oidc_issuer": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Exact OpenID Connect Provider issuer URL (e.g. https://idp.example.com/realms/prod or https://accounts.google.com)."
                    )
                    ui.input(
                        "Discovery Config URL (optional)",
                        value=s["oidc_config_url"],
                        on_change=lambda e: (s.update({"oidc_config_url": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional override URL if OIDC metadata is hosted outside <issuer>/.well-known/openid-configuration."
                    )
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Client ID *",
                        value=s["oidc_client_id"],
                        on_change=lambda e: (s.update({"oidc_client_id": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "OAuth 2.0 / OIDC client_id registered with the Identity Provider (e.g. nginx-gateway)."
                    )
                    ui.input(
                        "Client Secret *",
                        password=True,
                        password_toggle_button=True,
                        value=s["oidc_client_secret"],
                        on_change=lambda e: (s.update({"oidc_client_secret": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Confidential OAuth 2.0 client_secret issued by the Identity Provider."
                    )
                    ui.input(
                        "Scopes",
                        value=s["oidc_scope"],
                        on_change=lambda e: (s.update({"oidc_scope": e.value}), refresh()),
                    ).props("outlined dense").classes("w-52").tooltip(
                        "Space-separated OIDC scopes requested during authorization (e.g. openid profile email)."
                    )
                with ui.row().classes("w-full gap-3 items-center"):
                    ui.input(
                        "Redirect URI",
                        value=s["oidc_redirect_uri"],
                        on_change=lambda e: (s.update({"oidc_redirect_uri": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Relative callback URI handled by NGINX after IdP login redirect (e.g. /oidc_callback)."
                    )
                    ui.input(
                        "Logout URI",
                        value=s["oidc_logout_uri"],
                        on_change=lambda e: (s.update({"oidc_logout_uri": e.value}), refresh()),
                    ).props("outlined dense").classes("w-40").tooltip(
                        "Application path triggering OIDC session termination (e.g. /logout)."
                    )
                    ui.input(
                        "Session Timeout",
                        value=s["oidc_session_timeout"],
                        on_change=lambda e: (s.update({"oidc_session_timeout": e.value}), refresh()),
                    ).props("outlined dense").classes("w-36").tooltip(
                        "Maximum lifetime of established OIDC user sessions using NGINX time units (e.g. 8h, 30m, 1d)."
                    )
                    ui.checkbox(
                        "Fetch UserInfo",
                        value=s["oidc_userinfo"],
                        on_change=lambda e: (s.update({"oidc_userinfo": bool(e.value)}), refresh()),
                    ).tooltip(
                        "Enable querying the IdP UserInfo endpoint to enrich user claims after login."
                    )
        else:
            if s["server_type"] == "token":
                ui.select(
                    options={"bearer": "Bearer Token", "header": "Custom HTTP Header", "basic": "HTTP Basic Auth"},
                    label="Token Format",
                    value=s["token_type"],
                    on_change=lambda e: (s.update({"token_type": e.value}), rebuild(), refresh()),
                ).props("outlined dense").classes("w-64").tooltip(
                    "How credentials are injected into upstream or Source-of-Truth HTTP requests: Authorization Bearer, custom header, or Basic auth."
                )
                if s["token_type"] in ("bearer", "header"):
                    with ui.row().classes("w-full gap-3"):
                        if s["token_type"] == "header":
                            ui.input(
                                "Header Name *",
                                placeholder="X-API-Key",
                                value=s["token_location"],
                                on_change=lambda e: (s.update({"token_location": e.value}), refresh()),
                            ).props("outlined dense").classes("w-56").tooltip(
                                "HTTP request header name carrying the token (e.g. X-API-Key, Private-Token, X-Vault-Token)."
                            )
                        ui.input(
                            "Secret Token Value *",
                            password=True,
                            password_toggle_button=True,
                            value=s["token_value"],
                            on_change=lambda e: (s.update({"token_value": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "Raw secret token or API key sent to the upstream or GitOps Source-of-Truth server (e.g. ghp_xxx or glpat-xxx)."
                        )
                else:
                    with ui.row().classes("w-full gap-3"):
                        ui.input(
                            "Username *",
                            value=s["token_username"],
                            on_change=lambda e: (s.update({"token_username": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "HTTP Basic authentication username sent to the upstream or Source-of-Truth server (e.g. gitops-bot)."
                        )
                        ui.input(
                            "Password * (auto Base64-encoded)",
                            password=True,
                            password_toggle_button=True,
                            value=s["token_password"],
                            on_change=lambda e: (s.update({"token_password": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "HTTP Basic authentication password (plain text is automatically Base64-encoded in the declaration)."
                        )
            else:
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Client Certificate Name *",
                        value=s["srv_mtls_cert"],
                        on_change=lambda e: (s.update({"srv_mtls_cert": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Name of a TLS Certificate profile presented by NGINX to the upstream server via proxy_ssl_certificate (e.g. upstream_client_cert)."
                    )
                    ui.input(
                        "Client Key Name *",
                        value=s["srv_mtls_key"],
                        on_change=lambda e: (s.update({"srv_mtls_key": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Name of the matching TLS Private Key profile via proxy_ssl_certificate_key (e.g. upstream_client_key)."
                    )


def _render_authz_fields(s: dict[str, Any], rebuild: Callable[[], None], refresh: Callable[[], None]) -> None:
    ui.input(
        "Authorization Profile Name *",
        value=s["name"],
        on_change=lambda e: (s.update({"name": e.value}), refresh()),
    ).props("outlined dense").classes("w-full").tooltip(
        "Unique JWT RBAC profile identifier referenced in servers, locations, or API Gateways (e.g. jwt_admin_rbac)."
    )

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("JWT Claim Validation Rules").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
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
                ).props("outlined dense").classes("w-44").tooltip(
                    "JWT payload claim field to inspect (e.g. roles, scope, sub, aud, groups)."
                )
                ui.input(
                    "Authorized Values / Regexes (comma-separated)",
                    placeholder="admin, ~^ops-.*",
                    value=claim["values_csv"],
                    on_change=lambda e, c=claim: (c.update({"values_csv": e.value}), refresh()),
                ).props("outlined dense").classes("flex-1").tooltip(
                    "Comma-separated allowed claim values or NGINX regular expressions prefixed with '~' (e.g. admin, platform-ops, ~^ops-.*)."
                )
                ui.select(
                    options=[401, 403],
                    label="Deny Code",
                    value=claim["errorcode"],
                    on_change=lambda e, c=claim: (c.update({"errorcode": int(e.value)}), refresh()),
                ).props("outlined dense").classes("w-28").tooltip(
                    "HTTP status code returned when claim authorization fails: 401 Unauthorized or 403 Forbidden."
                )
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
        ).props("outlined dense").classes("flex-1").tooltip(
            "Unique limit_req_zone identifier referenced in locations or API Gateway rules (e.g. per_client_100rps)."
        )
        key_opts, key_val = select_opts_with_value(
            [
                "$binary_remote_addr",
                "$http_x_api_key",
                "$http_authorization",
                "$jwt_claim_sub",
                "$request_uri",
            ],
            s["key"],
        )
        ui.select(
            options=key_opts,
            label="Key Variable *",
            value=key_val,
            new_value_mode="add-unique",
            on_change=lambda e: (s.update({"key": e.value or ""}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "NGINX variable partitioning rate buckets (e.g. $binary_remote_addr per IP, $http_x_api_key per key, $jwt_claim_sub per user)."
        )

    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Shared Memory Zone Size (e.g. 10m)",
            value=s["size"],
            on_change=lambda e: (s.update({"size": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Shared memory allocated to store client counters (e.g. 10m stores ~160,000 IP addresses; 20m, 50m)."
        )
        ui.input(
            "Permitted Rate (e.g. 100r/s or 60r/m)",
            value=s["rate"],
            on_change=lambda e: (s.update({"rate": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Maximum sustained request rate expressed in requests/sec ('r/s') or requests/min ('r/m') (e.g. 100r/s, 300r/m)."
        )


def _render_resolver_fields(s: dict[str, Any], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Resolver Profile Name *",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Unique DNS resolver identifier referenced by HTTP/L4 servers and dynamic upstreams (e.g. coredns_internal)."
        )
        ui.input(
            "DNS Server IP or Hostname * (optional :port)",
            placeholder="8.8.8.8 or dns.corp.internal:53",
            value=s["address"],
            on_change=lambda e: (s.update({"address": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "DNS server IPv4/IPv6 address or FQDN with optional ':port' (e.g. 1.1.1.1, 10.96.0.10:53, or kube-dns.kube-system.svc.cluster.local)."
        )

    with ui.row().classes("w-full gap-3 items-center"):
        ui.input(
            "Cache TTL Override",
            placeholder="10s",
            value=s["valid"],
            on_change=lambda e: (s.update({"valid": e.value}), refresh()),
        ).props("outlined dense").classes("w-44").tooltip(
            "Override DNS response caching duration using time units (e.g. 10s, 1m; leave empty to use DNS record TTL)."
        )
        ui.input(
            "Resolution Timeout",
            placeholder="30s",
            value=s["timeout"],
            on_change=lambda e: (s.update({"timeout": e.value}), refresh()),
        ).props("outlined dense").classes("w-44").tooltip(
            "Maximum time NGINX waits for a DNS query answer before timing out (e.g. 5s, 15s, 30s)."
        )
        ui.checkbox(
            "IPv4 Lookup",
            value=s["ipv4"],
            on_change=lambda e: (s.update({"ipv4": bool(e.value)}), refresh()),
        ).tooltip("Enable resolving A (IPv4) records for dynamic upstream hostnames.")
        ui.checkbox(
            "IPv6 Lookup",
            value=s["ipv6"],
            on_change=lambda e: (s.update({"ipv6": bool(e.value)}), refresh()),
        ).tooltip("Enable resolving AAAA (IPv6) records (`ipv6=off` when unchecked).")


def _render_waf_fields(
    s: dict[str, Any],
    store: RedisStore,
    server_auth_recs: list[dict[str, Any]],
    rebuild: Callable[[], None],
    refresh: Callable[[], None],
) -> None:

    ui.toggle(
        {
            "policy": "F5 WAF Policy",
            "log_profile": "v5.7 WAF Log Profile",
        },
        value=s["subtype"],
        on_change=lambda e: (s.update({"subtype": e.value}), rebuild(), refresh()),
    ).props("no-caps unelevated toggle-color=primary").tooltip(
        "Choose whether to configure an F5 App Protect WAF security policy or a v5.7 WAF event log profile."
    )

    if s["subtype"] == "policy":
        with ui.row().classes("w-full gap-3"):
            ui.input(
                "WAF Policy Name *",
                value=s["name"],
                on_change=lambda e: (s.update({"name": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1").tooltip(
                "Unique WAF policy identifier referenced in servers and locations (e.g. strict_api_waf)."
            )
            ui.input(
                "Active Version Tag *",
                placeholder="v1",
                value=s["active_tag"],
                on_change=lambda e: (s.update({"active_tag": e.value}), refresh()),
            ).props("outlined dense").classes("w-44").tooltip(
                "Version tag actively enforced by NGINX when this WAF policy is attached (must match one version tag below, e.g. v1)."
            )

        with ui.column().classes("w-full nd-subcard p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Policy Versions").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
                ui.button(
                    "Add Version",
                    icon="add",
                    on_click=lambda: (
                        s["versions"].append(
                            {
                                "tag": f"v{len(s['versions']) + 1}",
                                "displayName": f"Revision v{len(s['versions']) + 1}",
                                "description": "",
                                "source_mode": "inline",
                                "content": SAMPLE_WAF_POLICY_JSON,
                                "url": "https://gitops.example.com/waf/strict_api_waf.json",
                                "server_auth": "",
                            }
                        ),
                        rebuild(),
                        refresh(),
                    ),
                ).props("outline dense no-caps size=sm")

            for idx, ver in enumerate(s["versions"]):
                v_mode = ver.get("source_mode", "inline")
                with ui.column().classes("w-full border border-slate-500/20 rounded-lg p-3 gap-3"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        ui.input(
                            "Version Tag *",
                            value=ver["tag"],
                            on_change=lambda e, v=ver: (v.update({"tag": e.value}), refresh()),
                        ).props("outlined dense").classes("w-32").tooltip(
                            "Unique revision tag within this WAF policy (e.g. v1, v2, prod-2026)."
                        )
                        ui.input(
                            "Display Name",
                            value=ver["displayName"],
                            on_change=lambda e, v=ver: (v.update({"displayName": e.value}), refresh()),
                        ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                            "Human-readable label for this policy revision (e.g. Baseline Blocking v1)."
                        )
                        ui.toggle(
                            {
                                "inline": "Paste JSON Policy",
                                "url": "Source of Truth URL",
                            },
                            value=v_mode,
                            on_change=lambda e, v=ver: (v.update({"source_mode": e.value}), rebuild(), refresh()),
                        ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                            "Paste a raw JSON WAF policy inline (auto Base64-encoded) or point to a remote HTTP(S) Source-of-Truth URL."
                        )
                        if len(s["versions"]) > 1:
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, i=idx: (s["versions"].pop(i), rebuild(), refresh()),
                            ).props("flat dense round color=negative")

                    if v_mode == "url":
                        v_auth_opts, v_auth_val = build_uuid_select_options(
                            server_auth_recs,
                            ver.get("server_auth", ""),
                            empty_label="(None - Public / Unauthenticated URL)",
                        )
                        ver["server_auth"] = v_auth_val or ""
                        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                            ui.input(
                                "Source of Truth URL (http:// or https://) *",
                                placeholder="https://gitops.example.com/waf/strict_api_waf.json",
                                value=ver.get("url", ""),
                                on_change=lambda e, v=ver: (v.update({"url": e.value}), refresh()),
                            ).props("outlined dense").classes("flex-1 min-w-[240px]").tooltip(
                                "HTTP(S) URL returning the F5 WAF policy JSON document (e.g. https://gitops.example.com/waf/strict_api_waf.json)."
                            )
                            ui.select(
                                options=v_auth_opts,
                                label="Upstream / SoT Authentication Profile",
                                value=v_auth_val or "",
                                on_change=lambda e, v=ver: (v.update({"server_auth": e.value or ""}), refresh()),
                            ).props("outlined dense").classes("w-72").tooltip(
                                "Optional Upstream/SoT authentication profile from Redis (Bearer, Header, Basic, mTLS) used to fetch the policy URL."
                            )
                    else:
                        with ui.row().classes("w-full items-center justify-between"):
                            ui.label("Paste WAF Policy JSON (automatically Base64-encoded in declaration)").classes(
                                "text-xs nd-muted"
                            )
                            ui.button(
                                "Load Sample Policy JSON",
                                icon="auto_fix_high",
                                on_click=lambda _, v=ver: (
                                    v.update({"content": SAMPLE_WAF_POLICY_JSON}),
                                    rebuild(),
                                    refresh(),
                                ),
                            ).props("flat dense no-caps size=xs color=primary")
                        ui.textarea(
                            "WAF Policy JSON *",
                            value=ver["content"],
                            on_change=lambda e, v=ver: (v.update({"content": e.value}), refresh()),
                        ).props("outlined dense rows=5").classes("w-full font-mono text-xs").tooltip(
                            "Declarative F5 WAF JSON policy document (e.g. {\"policy\": {\"name\": \"strict_api_waf\", \"enforcementMode\": \"blocking\", ...}})."
                        )
    else:
        # v5.7 WAF Security Log Profile: Paste JSON OR Fetch from Source of Truth URL + SoT Auth
        lp_mode = s.get("lp_source_mode", "inline")
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            ui.input(
                "WAF Log Profile Name *",
                value=s["lp_name"],
                on_change=lambda e: (s.update({"lp_name": e.value}), refresh()),
            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                "Unique v5.7 WAF security log profile identifier referenced in WAF logging rules (e.g. sec_log_all)."
            )
            ui.toggle(
                {
                    "inline": "Paste JSON Log Profile",
                    "url": "Source of Truth URL",
                },
                value=lp_mode,
                on_change=lambda e: (s.update({"lp_source_mode": e.value}), rebuild(), refresh()),
            ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                "Paste an F5 WAF Log Profile JSON document directly or fetch it from an HTTP(S) Source-of-Truth URL."
            )

        with ui.column().classes("w-full nd-subcard p-4 gap-3"):
            if lp_mode == "url":
                def _fetch_lp_now() -> None:
                    try:
                        fetched_txt = fetch_sot_text(
                            url=str(s.get("lp_url") or ""),
                            store=store,
                            server_auth_profile=str(s.get("lp_server_auth") or ""),
                        )
                        s["lp_json"] = fetched_txt
                        ui.notify("Fetched WAF Log Profile JSON from Source of Truth URL.", type="positive")
                        rebuild()
                        refresh()
                    except Exception as exc:
                        ui.notify(f"Fetch failed: {exc}", type="negative")

                lp_auth_opts, lp_auth_val = build_uuid_select_options(
                    server_auth_recs,
                    s.get("lp_server_auth", ""),
                    empty_label="(None - Public / Unauthenticated URL)",
                )
                s["lp_server_auth"] = lp_auth_val or ""
                with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                    ui.input(
                        "Source of Truth URL (http:// or https://) *",
                        placeholder="https://gitops.example.com/waf/sec_log_all.json",
                        value=s.get("lp_url", ""),
                        on_change=lambda e: s.update({"lp_url": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[240px]").tooltip(
                        "HTTP(S) URL serving the F5 WAF security log profile JSON (e.g. https://gitops.example.com/waf/sec_log_all.json)."
                    )
                    ui.select(
                        options=lp_auth_opts,
                        label="Upstream / SoT Authentication Profile",
                        value=lp_auth_val or "",
                        on_change=lambda e: s.update({"lp_server_auth": e.value or ""}),
                    ).props("outlined dense").classes("w-72").tooltip(
                        "Optional Upstream/SoT authentication profile from Redis used when downloading the log profile JSON."
                    )

                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.checkbox(
                        "Fetch JSON from URL automatically on Save",
                        value=bool(s.get("lp_fetch_on_save", True)),
                        on_change=lambda e: s.update({"lp_fetch_on_save": bool(e.value)}),
                    ).tooltip(
                        "When enabled, saving this profile fetches the latest JSON from the Source-of-Truth URL and compiles it into v5.7 format."
                    )
                    ui.button(
                        "Fetch & Preview JSON Now",
                        icon="cloud_download",
                        on_click=_fetch_lp_now,
                    ).props("outline dense no-caps size=sm color=primary")

                ui.textarea(
                    "Fetched / Cached Log Profile JSON",
                    value=s.get("lp_json", SAMPLE_WAF_LOG_PROFILE_JSON),
                    on_change=lambda e: (s.update({"lp_json": e.value}), refresh()),
                ).props("outlined dense rows=5").classes("w-full font-mono text-xs").tooltip(
                    "F5 WAF Log Profile JSON defining filter.request_type ('all', 'illegal', 'blocked') and content format ('default', 'grpc', 'arcsight', 'user-defined')."
                )
            else:
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Paste F5 App Protect Log Profile JSON").classes(
                        "text-xs nd-muted"
                    )
                    ui.button(
                        "Load Sample Log Profile JSON",
                        icon="auto_fix_high",
                        on_click=lambda: (
                            s.update({"lp_json": SAMPLE_WAF_LOG_PROFILE_JSON}),
                            rebuild(),
                            refresh(),
                        ),
                    ).props("flat dense no-caps size=xs color=primary")
                ui.textarea(
                    "WAF Log Profile JSON *",
                    value=s.get("lp_json", SAMPLE_WAF_LOG_PROFILE_JSON),
                    on_change=lambda e: (s.update({"lp_json": e.value}), refresh()),
                ).props("outlined dense rows=6").classes("w-full font-mono text-xs").tooltip(
                    "F5 WAF Log Profile JSON defining filter.request_type ('all', 'illegal', 'blocked') and content format ('default', 'grpc', 'arcsight', 'user-defined')."
                )


def _evaluate_tls_profile_error(s: dict[str, Any]) -> str | None:
    """Return a validation error message if the current TLS certificate or private key cannot be parsed."""
    asset_kind = str(s.get("asset_kind") or "certificate").strip().lower()
    mode = str(s.get("cert_source_mode") or "inline").strip().lower()
    if mode == "url":
        c_url = str(s.get("cert_url") or "").strip()
        if not c_url.lower().startswith(("http://", "https://")):
            return "TLS Source-of-Truth URL must start with http:// or https://"
        fetched = s.get("cert_fetched_info")
        if isinstance(fetched, dict):
            valid_flag = fetched.get("valid_key") if asset_kind == "key" else fetched.get("valid_x509")
            if not valid_flag:
                return str(fetched.get("error") or f"Fetched TLS {asset_kind} PEM cannot be parsed.")
        return None

    raw_pem = str(s.get("cert_pem") or "")
    if asset_kind == "key":
        k_res = inspect_pem_private_key(raw_pem)
        if not k_res.get("valid_key"):
            return str(k_res.get("error") or "Invalid TLS private key PEM.")
        return None
    c_res = inspect_pem_certificate(raw_pem)
    if not c_res.get("valid_x509"):
        return str(c_res.get("error") or "Invalid X.509 certificate PEM.")
    return None


def _render_tls_invalid_error_banner(container: Any, asset_kind: str, error_text: str) -> None:
    kind_title = "TLS Private Key" if asset_kind == "key" else "TLS Certificate"
    with container:
        with ui.column().classes(
            "w-full rounded-lg border border-red-500/45 bg-red-500/10 px-3.5 py-2.5 gap-1 nd-tls-invalid-banner"
        ):
            with ui.row().classes("items-center gap-1.5"):
                ui.icon("cancel", size="16px").classes("text-red-500 shrink-0")
                ui.label(f"Invalid {kind_title} — Profile Errored (Cannot Save)").classes(
                    "text-xs font-bold text-red-600 dark:text-red-300"
                )
            ui.label(error_text).classes("text-xs text-red-600 dark:text-red-300 font-mono break-all")


def _render_x509_info_panel(container: Any, cert_info: dict[str, Any] | None) -> None:
    """Populate *container* with decoded X.509 certificate metadata (CN, Subject DN, Issuer DN, Validity, SANs)."""
    container.clear()
    if not isinstance(cert_info, dict):
        return
    if not cert_info.get("valid_x509"):
        _render_tls_invalid_error_banner(
            container,
            "certificate",
            str(cert_info.get("error") or "Unable to decode X.509 certificate."),
        )
        return
    with container:
        exp_state = str(cert_info.get("expiry_status") or "valid")
        days_rem = int(cert_info.get("days_remaining") or 0)
        if exp_state == "expired":
            badge_txt = "Expired"
            badge_var = "red"
            hdr_icon = "cancel"
            hdr_col = "text-red-500"
        elif exp_state == "expiring_soon":
            badge_txt = f"Expires in {days_rem}d"
            badge_var = "amber"
            hdr_icon = "error"
            hdr_col = "text-amber-500"
        else:
            badge_txt = f"Valid ({days_rem}d left)"
            badge_var = "emerald"
            hdr_icon = "verified"
            hdr_col = "text-emerald-500"

        with ui.column().classes("w-full rounded-lg border border-slate-400/25 bg-slate-500/5 p-3.5 gap-2 nd-tls-cert-info"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon(hdr_icon, size="16px").classes(f"{hdr_col} shrink-0")
                    ui.label("X.509 Certificate Information").classes("text-xs font-bold uppercase tracking-wider")
                with ui.row().classes("items-center gap-1.5"):
                    nd_badge(badge_txt, variant=badge_var, extra_classes="text-[11px] font-mono")
                    if cert_info.get("public_key_algorithm"):
                        nd_badge(str(cert_info["public_key_algorithm"]), variant="sky", extra_classes="text-[11px] font-mono")

            def _kv_row(label_txt: str, value_txt: str) -> None:
                if not value_txt:
                    return
                with ui.row().classes("w-full items-baseline gap-2 no-wrap text-xs"):
                    ui.label(f"{label_txt}:").classes("w-28 shrink-0 font-semibold nd-muted")
                    ui.label(value_txt).classes("font-mono text-[11px] break-all flex-1")

            _kv_row("Common Name", str(cert_info.get("common_name") or "(none)"))
            _kv_row("Subject DN", str(cert_info.get("subject_dn") or ""))
            _kv_row("Issuer DN", str(cert_info.get("issuer_dn") or ""))
            _kv_row(
                "Validity",
                f"{cert_info.get('not_before', '')}  →  {cert_info.get('not_after', '')}",
            )
            sans = cert_info.get("sans") or []
            if sans:
                _kv_row("SANs", ", ".join(str(x) for x in sans))
            _kv_row(
                "Details",
                f"{cert_info.get('version', 'v3')} · Sig: {cert_info.get('signature_algorithm', '')} · Serial: {cert_info.get('serial_number', '')}",
            )


def _render_private_key_info_panel(container: Any, key_info: dict[str, Any] | None) -> None:
    """Populate *container* with decoded PEM Private Key metadata or red invalid-key banner."""
    container.clear()
    if not isinstance(key_info, dict):
        return
    if not key_info.get("valid_key"):
        _render_tls_invalid_error_banner(
            container,
            "key",
            str(key_info.get("error") or "Unable to parse PEM private key."),
        )
        return
    with container:
        with ui.column().classes("w-full rounded-lg border border-slate-400/25 bg-slate-500/5 p-3.5 gap-2 nd-tls-key-info"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("vpn_key", size="16px").classes("text-emerald-500 shrink-0")
                    ui.label("TLS Private Key Information").classes("text-xs font-bold uppercase tracking-wider")
                with ui.row().classes("items-center gap-1.5"):
                    nd_badge("Valid Key", variant="emerald", extra_classes="text-[11px] font-mono")
                    if key_info.get("format"):
                        nd_badge(str(key_info["format"]), variant="sky", extra_classes="text-[11px] font-mono")
                    if key_info.get("key_algorithm"):
                        nd_badge(str(key_info["key_algorithm"]), variant="sky", extra_classes="text-[11px] font-mono")


def _render_tls_fields(
    s: dict[str, Any],
    store: RedisStore,
    server_auth_recs: list[dict[str, Any]],
    rebuild: Callable[[], None],
    refresh: Callable[[], None],
) -> None:

    def _switch_kind(e: Any) -> None:
        new_kind = e.value
        s["asset_kind"] = new_kind
        s["effective_category"] = "certificates"
        s["cert_fetched_info"] = None
        if new_kind == "key" and s.get("cert_pem") == SAMPLE_PEM_CERT:
            s["cert_pem"] = SAMPLE_PEM_KEY
            if s.get("cert_url", "").endswith(".crt"):
                s["cert_url"] = "https://gitops.example.com/certs/edge.key"
        elif new_kind == "certificate" and s.get("cert_pem") == SAMPLE_PEM_KEY:
            s["cert_pem"] = SAMPLE_PEM_CERT
            if s.get("cert_url", "").endswith(".key"):
                s["cert_url"] = "https://gitops.example.com/certs/edge.crt"
        rebuild()
        refresh()

    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
        ui.toggle(
            {
                "certificate": "TLS Certificate",
                "key": "TLS Private Key",
            },
            value=s["asset_kind"] if s["asset_kind"] in ("certificate", "key") else "certificate",
            on_change=_switch_kind,
        ).props("no-caps unelevated toggle-color=primary").tooltip(
            "Choose whether this entry stores a public X.509 Certificate/CA chain ('certificate') or a Private Key ('key')."
        )

        ui.toggle(
            {
                "inline": "Paste PEM",
                "url": "Source of Truth URL",
            },
            value=s.get("cert_source_mode", "inline"),
            on_change=lambda e: (s.update({"cert_source_mode": e.value, "cert_fetched_info": None}), rebuild(), refresh()),
        ).props("dense no-caps unelevated toggle-color=primary").tooltip(
            "Paste PEM-encoded certificate/key text directly or fetch from a remote HTTP(S) Source-of-Truth URL."
        )

    ui.input(
        "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)",
        value=s["cert_name"],
        on_change=lambda e: (s.update({"cert_name": e.value}), refresh()),
    ).props("outlined dense").classes("w-full").tooltip(
        "Unique TLS asset identifier referenced by HTTPS server listeners or mTLS profiles (e.g. edge_tls_cert, edge_tls_key)."
    )

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        is_key_asset = s.get("asset_kind") == "key"
        if s.get("cert_source_mode", "inline") == "url":
            sot_info_box: Any = None

            def _fetch_and_inspect_sot() -> None:
                valid_field = "valid_key" if s.get("asset_kind") == "key" else "valid_x509"
                try:
                    fetched_pem = fetch_sot_text(
                        url=str(s.get("cert_url") or ""),
                        store=store,
                        server_auth_profile=str(s.get("cert_server_auth") or ""),
                    )
                    parsed = (
                        inspect_pem_private_key(fetched_pem)
                        if s.get("asset_kind") == "key"
                        else inspect_pem_certificate(fetched_pem)
                    )
                except Exception as exc:
                    parsed = {
                        valid_field: False,
                        "error": f"Failed to fetch PEM from Source of Truth URL: {exc}",
                    }
                s["cert_fetched_info"] = parsed
                if sot_info_box is not None:
                    if s.get("asset_kind") == "key":
                        _render_private_key_info_panel(sot_info_box, parsed)
                    else:
                        _render_x509_info_panel(sot_info_box, parsed)
                refresh()
                if parsed.get(valid_field):
                    if s.get("asset_kind") == "key":
                        ui.notify(
                            f"Fetched valid {parsed.get('format', 'PEM')} private key ({parsed.get('key_algorithm', '')})",
                            type="positive",
                        )
                    else:
                        ui.notify(
                            f"Fetched X.509 certificate (CN={parsed.get('common_name') or 'n/a'})",
                            type="positive",
                        )
                else:
                    ui.notify(str(parsed.get("error") or "Invalid PEM"), type="negative")

            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                ui.input(
                    "Source of Truth URL (http:// or https://) *",
                    placeholder="https://gitops.example.com/certs/edge.key"
                    if is_key_asset
                    else "https://gitops.example.com/certs/edge.crt",
                    value=s.get("cert_url", ""),
                    on_change=lambda e: (
                        s.update({"cert_url": e.value, "cert_fetched_info": None}),
                        sot_info_box.clear() if sot_info_box is not None else None,
                        refresh(),
                    ),
                ).props("outlined dense").classes("flex-1 min-w-[240px]").tooltip(
                    "HTTP(S) URL returning the PEM-encoded certificate or private key (e.g. https://vault.example.com/pki/edge.crt)."
                )
                cert_auth_opts, cert_auth_val = build_uuid_select_options(
                    server_auth_recs,
                    s.get("cert_server_auth", ""),
                    empty_label="(None - Public / Unauthenticated URL)",
                )
                s["cert_server_auth"] = cert_auth_val or ""
                ui.select(
                    options=cert_auth_opts,
                    label="Upstream / SoT Authentication Profile",
                    value=cert_auth_val or "",
                    on_change=lambda e: (
                        s.update({"cert_server_auth": e.value or "", "cert_fetched_info": None}),
                        sot_info_box.clear() if sot_info_box is not None else None,
                        refresh(),
                    ),
                ).props("outlined dense").classes("w-72").tooltip(
                    "Optional Upstream/SoT authentication profile from Redis used to authenticate requests to the certificate/key URL."
                )
                ui.button(
                    "Fetch & Inspect Key" if is_key_asset else "Fetch & Inspect Cert",
                    icon="cloud_download",
                    on_click=_fetch_and_inspect_sot,
                ).props("outline dense no-caps color=primary").classes("px-3").tooltip(
                    "Fetch the remote PEM from the Source-of-Truth URL and validate/inspect its structure."
                )

            sot_info_box = ui.column().classes("w-full")
            if isinstance(s.get("cert_fetched_info"), dict):
                if is_key_asset:
                    _render_private_key_info_panel(sot_info_box, s["cert_fetched_info"])
                else:
                    _render_x509_info_panel(sot_info_box, s["cert_fetched_info"])
        else:
            sample_pem = SAMPLE_PEM_KEY if is_key_asset else SAMPLE_PEM_CERT
            inline_info_box: Any = None

            def _on_pem_change(new_pem: str) -> None:
                s["cert_pem"] = new_pem
                if inline_info_box is not None:
                    if s.get("asset_kind") == "key":
                        _render_private_key_info_panel(inline_info_box, inspect_pem_private_key(new_pem))
                    else:
                        _render_x509_info_panel(inline_info_box, inspect_pem_certificate(new_pem))
                refresh()

            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Paste PEM-encoded certificate or private key (automatically Base64-encoded)").classes(
                    "text-xs nd-muted"
                )
                ui.button(
                    "Load Sample PEM",
                    icon="auto_fix_high",
                    on_click=lambda: (s.update({"cert_pem": sample_pem}), rebuild(), refresh()),
                ).props("flat dense no-caps size=xs color=primary")
            ui.textarea(
                "PEM Certificate / Private Key *",
                value=s.get("cert_pem", sample_pem),
                on_change=lambda e: _on_pem_change(str(e.value or "")),
            ).props("outlined dense rows=6").classes("w-full font-mono text-xs").tooltip(
                "PEM block starting with '-----BEGIN CERTIFICATE-----' or '-----BEGIN PRIVATE KEY-----' (auto Base64-encoded in declaration)."
            )
            inline_info_box = ui.column().classes("w-full")
            cur_pem = str(s.get("cert_pem") or "")
            if is_key_asset:
                _render_private_key_info_panel(inline_info_box, inspect_pem_private_key(cur_pem))
            else:
                _render_x509_info_panel(inline_info_box, inspect_pem_certificate(cur_pem))


def _render_cache_fields(s: dict[str, Any], refresh: Callable[[], None]) -> None:
    with ui.row().classes("w-full gap-3"):
        ui.input(
            "Cache Profile Name * (alphanumeric, '-', '_')",
            value=s["cache_name"],
            on_change=lambda e: (s.update({"cache_name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Unique NGINX proxy_cache_path zone identifier referenced by servers, locations, or API Gateways (e.g. edge_response_cache)."
        )
        ui.input(
            "Disk Cache Base Path",
            placeholder="/var/cache/nginx or /tmp",
            value=s["cache_basepath"],
            on_change=lambda e: (s.update({"cache_basepath": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1").tooltip(
            "Filesystem directory path on NGINX instances where cached responses are stored on disk (e.g. /var/cache/nginx or /tmp)."
        )

    with ui.row().classes("w-full gap-3 flex-wrap"):
        ui.input(
            "Keys Memory Zone Size",
            placeholder="20m",
            value=s["cache_size"],
            on_change=lambda e: (s.update({"cache_size": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
            "Shared memory size allocated for cache keys and metadata (e.g. 10m, 20m; 1m holds ~8,000 cache keys)."
        )
        ui.input(
            "Inactive Entry Eviction TTL",
            placeholder="10m",
            value=s["cache_ttl"],
            on_change=lambda e: (s.update({"cache_ttl": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
            "Duration after which unaccessed cached items are removed from disk (`inactive=`, e.g. 10m, 1h, 24h)."
        )
        ui.input(
            "Max Disk Cache Size (optional)",
            placeholder="1g",
            value=s["cache_max_size"],
            on_change=lambda e: (s.update({"cache_max_size": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
            "Optional upper disk-usage limit before NGINX cache manager evicts least-recently-used responses (e.g. 500m, 2g)."
        )
        ui.input(
            "Minimum Free Disk Space (optional)",
            placeholder="100m",
            value=s["cache_min_free"],
            on_change=lambda e: (s.update({"cache_min_free": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
            "Optional minimum free filesystem space threshold before automatic cache pruning begins (e.g. 100m, 1g)."
        )


DEFAULT_HTTP_LOG_FMT = '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent'
DEFAULT_STREAM_LOG_FMT = "$remote_addr [$time_local] $protocol $status $bytes_sent $bytes_received $session_time"


def _render_logging_fields(s: dict[str, Any], rebuild: Callable[[], None], refresh: Callable[[], None]) -> None:
    def _on_scope_change(e: Any) -> None:
        new_scope = e.value
        s["log_scope"] = new_scope
        if new_scope == "stream":
            if s.get("builtin_format") in ("combined", "main"):
                s["builtin_format"] = "stream-main"
            if s.get("custom_format_string") == DEFAULT_HTTP_LOG_FMT:
                s["custom_format_string"] = DEFAULT_STREAM_LOG_FMT
            if s.get("access_destination") == "/var/log/nginx/access.log":
                s["access_destination"] = "/var/log/nginx/stream-access.log"
            if s.get("error_destination") == "/var/log/nginx/error.log":
                s["error_destination"] = "/var/log/nginx/stream-error.log"
        else:
            if s.get("builtin_format") == "stream-main":
                s["builtin_format"] = "combined"
            if s.get("custom_format_string") == DEFAULT_STREAM_LOG_FMT:
                s["custom_format_string"] = DEFAULT_HTTP_LOG_FMT
            if s.get("access_destination") == "/var/log/nginx/stream-access.log":
                s["access_destination"] = "/var/log/nginx/access.log"
            if s.get("error_destination") == "/var/log/nginx/stream-error.log":
                s["error_destination"] = "/var/log/nginx/error.log"
        rebuild()
        refresh()

    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
        ui.toggle(
            {
                "http": "HTTP / API Gateway",
                "stream": "Stream TCP / UDP",
            },
            value=s.get("log_scope", "http"),
            on_change=_on_scope_change,
        ).props("no-caps unelevated toggle-color=primary").tooltip(
            "Select whether this Log Profile targets HTTP/HTTPS servers, locations & API Gateways or Layer 4 TCP/UDP stream servers."
        )

    ui.input(
        "Log Profile Name * (alphanumeric, '-', '_')",
        value=s["name"],
        on_change=lambda e: (s.update({"name": e.value}), refresh()),
    ).props("outlined dense").classes("w-full").tooltip(
        "Unique Log Profile identifier referenced by HTTP/API Gateway or Stream servers (e.g. edge_http_log, stream_audit_log)."
    )

    is_stream = s.get("log_scope") == "stream"

    # Access Log Subcard
    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("Access Logging").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
            ui.switch(
                "Enable Access Log",
                value=bool(s.get("access_enabled", True)),
                on_change=lambda e: (s.update({"access_enabled": bool(e.value)}), rebuild(), refresh()),
            ).tooltip(
                "Configure NGINX access_log destination, format, and optional conditional logging (use destination 'off' to disable inherited access logs)."
            )

        if s.get("access_enabled"):
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                ui.input(
                    "Access Log Destination * (file path, syslog:..., or 'off')",
                    placeholder="/var/log/nginx/access.log or syslog:server=127.0.0.1:514",
                    value=s.get("access_destination", ""),
                    on_change=lambda e: (s.update({"access_destination": e.value}), refresh()),
                ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                    "File path, syslog endpoint, or 'off' (e.g. /var/log/nginx/access.log, syslog:server=10.0.0.5:514,tag=nginx, or off)."
                )
                ui.toggle(
                    {
                        "builtin": "Built-in / Existing Format",
                        "custom": "Bundle Custom Log Format",
                    },
                    value=s.get("format_mode", "builtin"),
                    on_change=lambda e: (s.update({"format_mode": e.value}), rebuild(), refresh()),
                ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                    "Reference an existing NGINX log format (e.g. combined, main, stream-main) or bundle a custom log format definition with this profile."
                )

            if s.get("format_mode") == "custom":
                with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                    ui.input(
                        "Custom Format Name *",
                        value=s.get("custom_format_name", ""),
                        on_change=lambda e: (s.update({"custom_format_name": e.value}), refresh()),
                    ).props("outlined dense").classes("w-52").tooltip(
                        "Unique custom log format name automatically bundled with this profile (e.g. json_analytics, stream_audit)."
                    )
                    ui.select(
                        options=["default", "json", "none"],
                        label="Escape Mode",
                        value=s.get("custom_format_escape", "default"),
                        on_change=lambda e: (s.update({"custom_format_escape": e.value}), refresh()),
                    ).props("outlined dense").classes("w-36").tooltip(
                        "Character escaping applied to NGINX variables in log entries: 'default', 'json', or 'none'."
                    )
                    ui.input(
                        "Condition Variable (optional)",
                        placeholder="$loggable",
                        value=s.get("access_condition", ""),
                        on_change=lambda e: (s.update({"access_condition": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                        "Optional NGINX variable appended as 'if=<condition>' on access_log; logs only when non-empty and not '0' (e.g. $loggable)."
                    )
                ui.input(
                    "Log Format Pattern *",
                    value=s.get("custom_format_string", ""),
                    on_change=lambda e: (s.update({"custom_format_string": e.value}), refresh()),
                ).props("outlined dense").classes("w-full font-mono text-xs").tooltip(
                    "NGINX log_format string using stream variables ($protocol, $session_time, $bytes_sent) or HTTP variables ($request, $status, $upstream_response_time)."
                )
            else:
                builtin_presets = ["stream-main"] if is_stream else ["combined", "main"]
                fmt_opts, fmt_val = select_opts_with_value(builtin_presets, s.get("builtin_format", builtin_presets[0]))
                with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                    ui.select(
                        options=fmt_opts,
                        label="Log Format Name *",
                        value=fmt_val,
                        new_value_mode="add-unique",
                        on_change=lambda e: (s.update({"builtin_format": e.value or ""}), refresh()),
                    ).props("outlined dense").classes("w-64").tooltip(
                        "Built-in or pre-declared NGINX log_format name ('stream-main' for Stream TCP/UDP; 'combined' or 'main' for HTTP)."
                    )
                    ui.input(
                        "Condition Variable (optional)",
                        placeholder="$loggable",
                        value=s.get("access_condition", ""),
                        on_change=lambda e: (s.update({"access_condition": e.value}), refresh()),
                    ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                        "Optional NGINX variable appended as 'if=<condition>' on access_log; logs only when non-empty and not '0' (e.g. $loggable)."
                    )

    # Error Log Subcard
    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
            ui.label("Error Logging").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
            ui.switch(
                "Enable Error Log",
                value=bool(s.get("error_enabled", True)),
                on_change=lambda e: (s.update({"error_enabled": bool(e.value)}), rebuild(), refresh()),
            ).tooltip("Configure NGINX error_log destination and minimum severity level.")

        if s.get("error_enabled"):
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                ui.input(
                    "Error Log Destination * (file path, stderr, or syslog:...)",
                    placeholder="/var/log/nginx/error.log or stderr",
                    value=s.get("error_destination", ""),
                    on_change=lambda e: (s.update({"error_destination": e.value}), refresh()),
                ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                    "File path, 'stderr', or syslog endpoint for NGINX error_log (e.g. /var/log/nginx/error.log, stderr, or syslog:server=10.0.0.5:514)."
                )
                ui.select(
                    options=["debug", "info", "notice", "warn", "error", "crit", "alert", "emerg"],
                    label="Severity Level *",
                    value=s.get("error_level", "info"),
                    on_change=lambda e: (s.update({"error_level": e.value or "info"}), refresh()),
                ).props("outlined dense").classes("w-44").tooltip(
                    "Minimum severity level written to error_log (from most verbose 'debug' / 'info' / 'warn' to 'error' / 'crit' / 'emerg')."
                )


def _render_njs_fields(
    s: dict[str, Any],
    store: RedisStore,
    server_auth_recs: list[dict[str, Any]],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    rebuild: Callable[[], None],
    refresh: Callable[[], None],
) -> None:

    async def _handle_njs_upload(e: events.UploadEventArguments) -> None:
        text = await e.file.text()
        s["njs_source_mode"] = "inline"
        s["njs_code"] = text
        s["njs_check_result"] = None
        rebuild()
        refresh()

    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
        ui.input(
            "njs Profile Name * (alphanumeric, '-', '_')",
            placeholder="njs_edge_handlers",
            value=s["name"],
            on_change=lambda e: (s.update({"name": e.value}), refresh()),
        ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
            "Unique NGINX JavaScript module identifier imported via 'js_import' and referenced by HTTP, Server, and Location njs hooks (e.g. njs_set_variable)."
        )
        ui.toggle(
            {
                "inline": "Inline JavaScript",
                "url": "Source of Truth URL",
            },
            value=s.get("njs_source_mode", "inline"),
            on_change=lambda e: (s.update({"njs_source_mode": e.value}), rebuild(), refresh()),
        ).props("dense no-caps unelevated toggle-color=primary").tooltip(
            "Author or upload an ES module (.js) directly (auto Base64-encoded) or fetch it from an HTTP(S) Source-of-Truth URL."
        )

    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        if s.get("njs_source_mode", "inline") == "url":
            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                ui.input(
                    "Source of Truth JavaScript URL (http:// or https://) *",
                    placeholder="https://gitops.example.com/njs/edge_handlers.js",
                    value=s.get("njs_url", ""),
                    on_change=lambda e: (s.update({"njs_url": e.value}), refresh()),
                ).props("outlined dense").classes("flex-1 min-w-[240px]").tooltip(
                    "HTTP(S) URL returning the NGINX JavaScript (.js) module file (e.g. https://gitops.example.com/njs/edge_handlers.js)."
                )
                njs_auth_opts, njs_auth_val = build_uuid_select_options(
                    server_auth_recs,
                    s.get("njs_server_auth", ""),
                    empty_label="(None - Public URL)",
                )
                s["njs_server_auth"] = njs_auth_val or ""
                ui.select(
                    options=njs_auth_opts,
                    label="Upstream / SoT Authentication Profile",
                    value=njs_auth_val or "",
                    on_change=lambda e: (s.update({"njs_server_auth": e.value or ""}), refresh()),
                ).props("outlined dense").classes("w-72").tooltip(
                    "Optional Upstream/SoT authentication profile from Redis used by NGINX Declarative API to fetch the remote JavaScript URL."
                )
        else:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label(
                    "Write or upload an NGINX JavaScript ES module (`export default { fnName };` — drag bottom-right corner to resize vertically)"
                ).classes("text-xs nd-muted")
                ui.button(
                    "Load Sample njs",
                    icon="auto_fix_high",
                    on_click=lambda: (
                        s.update({"njs_code": SAMPLE_NJS_CODE, "njs_check_result": None}),
                        rebuild(),
                        refresh(),
                    ),
                ).props("flat dense no-caps size=xs color=primary").tooltip(
                    "Reset editor to a sample njs ES module exporting njsSetVariable and njsSetContent."
                )

            ui.upload(
                label="Drop or select .js / .mjs file to import",
                auto_upload=True,
                max_files=1,
                on_upload=_handle_njs_upload,
            ).props("flat bordered accept=.js,.mjs").classes("w-full").tooltip(
                "Upload a local NGINX JavaScript (.js or .mjs) module file into the inline editor."
            )

            with ui.element("div").classes("w-full nd-code-box-resizable").tooltip(
                "NGINX JavaScript (njs) ES module source code (vertically resizable — drag bottom-right corner); auto Base64-encoded in declaration."
            ):
                njs_cm = ui.codemirror(
                    value=s.get("njs_code", SAMPLE_NJS_CODE),
                    language="JavaScript",
                    theme=cm_theme(is_dark_getter()),
                    on_change=lambda e: (s.update({"njs_code": e.value}), refresh()),
                ).classes("w-full text-xs")
                register_editor(njs_cm)

    # ---------------- njs CLI Source Check & Troubleshooting Panel ----------------
    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
            with ui.column().classes("gap-0.5"):
                ui.label("Debug & Troubleshoot with njs CLI").classes(
                    "text-xs font-bold uppercase tracking-wider text-emerald-500"
                )
                ui.label(
                    "Compile, syntax-check, inspect exported handlers, and evaluate test calls using the standalone NGINX JavaScript CLI (nginx.org/en/docs/njs/cli.html)."
                ).classes("text-[11px] nd-muted leading-snug")

            ui.button(
                "Check with njs CLI",
                icon="terminal",
                on_click=lambda: _run_njs_cli_check(),
            ).props("outline dense no-caps color=primary").classes("px-3").tooltip(
                "Validate JavaScript syntax, ES module exports, and optional test expression via the standalone njs CLI."
            )

        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
            ui.input(
                "Test Expression (optional, 'mod' = default export)",
                placeholder="mod.njsSetVariable({ uri: '/v1/pets' })",
                value=s.get("njs_test_expr", ""),
                on_change=lambda e: s.update({"njs_test_expr": e.value}),
            ).props("outlined dense").classes("flex-1 min-w-[240px] font-mono text-xs").tooltip(
                "Optional JavaScript expression evaluated against your module's default export 'mod' using a mocked NGINX request object (e.g. mod.njsSetVariable({ uri: '/test' }))."
            )
            ui.checkbox(
                "Disassemble Bytecode (-d)",
                value=bool(s.get("njs_disassemble", False)),
                on_change=lambda e: s.update({"njs_disassemble": bool(e.value)}),
            ).tooltip("Pass '-d' to the njs CLI to output disassembled VM bytecode for deep troubleshooting.")

        diag_container = ui.column().classes("w-full gap-2")

        def _render_diag_result() -> None:
            diag_container.clear()
            res = s.get("njs_check_result")
            if not isinstance(res, dict):
                return
            with diag_container:
                cli_ok = bool(res.get("cli_available"))
                is_valid = bool(res.get("valid"))
                status_text = (
                    "njs Check Passed"
                    if is_valid
                    else ("njs Check Failed" if cli_ok else "njs CLI Unavailable")
                )
                status_variant = "emerald" if is_valid else ("red" if cli_ok else "amber")

                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        nd_badge(status_text, variant=status_variant, extra_classes="text-xs")
                        if res.get("njs_version"):
                            nd_badge(
                                f"njs {res['njs_version']}",
                                variant="sky",
                                extra_classes="text-[11px] font-mono",
                            )
                        if res.get("exit_code") is not None:
                            nd_badge(
                                f"exit {res['exit_code']} · {res.get('duration_ms', 0)}ms",
                                variant="neutral",
                                extra_classes="text-[11px] font-mono",
                            )
                    if res.get("command"):
                        ui.label(f"$ {res['command']}").classes("text-[11px] font-mono nd-muted")

                if is_valid:
                    exports = res.get("exports") or []
                    with ui.row().classes("w-full items-center gap-1.5 flex-wrap"):
                        ui.label("Exported handlers:").classes("text-xs font-semibold nd-muted")
                        if exports:
                            for fn_name in exports:
                                nd_badge(fn_name, variant="sky", extra_classes="text-[11px] font-mono")
                        else:
                            ui.label("None detected (export handlers via `export default { fnName };`)").classes(
                                "text-xs text-amber-500"
                            )

                if res.get("expression_output"):
                    with ui.column().classes("w-full gap-1"):
                        ui.label("Expression Output:").classes("text-xs font-semibold text-emerald-500")
                        ui.code(str(res["expression_output"]), language="text").classes("w-full text-xs")

                combined_io = "\n".join(
                    part for part in (str(res.get("stderr") or "").strip(), str(res.get("stdout") or "").strip()) if part
                )
                if combined_io:
                    with ui.column().classes("w-full gap-1"):
                        lbl_txt = "Diagnostic / Console Output:" if is_valid else "njs CLI Error Details:"
                        lbl_cls = "text-xs font-semibold nd-muted" if is_valid else "text-xs font-semibold text-red-400"
                        ui.label(lbl_txt).classes(lbl_cls)
                        ui.code(combined_io, language="text").classes("w-full text-xs max-h-60 overflow-auto")

        def _run_njs_cli_check() -> None:
            try:
                if s.get("njs_source_mode") == "url":
                    js_source = fetch_sot_text(
                        url=str(s.get("njs_url") or ""),
                        store=store,
                        server_auth_profile=str(s.get("njs_server_auth") or ""),
                    )
                else:
                    js_source = str(s.get("njs_code") or "")

                res = check_njs_source(
                    code=js_source,
                    profile_name=str(s.get("name") or "module"),
                    disassemble=bool(s.get("njs_disassemble", False)),
                    expression=str(s.get("njs_test_expr") or ""),
                    njs_bin=store.settings.njs_bin,
                )
                s["njs_check_result"] = res
                _render_diag_result()

                if res.get("valid"):
                    exp_list = ", ".join(res.get("exports") or []) or "no default exports"
                    ui.notify(f"njs CLI check passed ({exp_list})", type="positive")
                elif not res.get("cli_available"):
                    ui.notify("njs CLI binary not found on host PATH.", type="warning")
                else:
                    ui.notify("njs CLI reported syntax or runtime errors.", type="negative")
            except Exception as exc:
                s["njs_check_result"] = {
                    "valid": False,
                    "cli_available": True,
                    "njs_version": None,
                    "command": "njs",
                    "exit_code": 1,
                    "stdout": "",
                    "stderr": str(exc),
                    "exports": [],
                    "expression_output": "",
                    "duration_ms": 0.0,
                }
                _render_diag_result()
                ui.notify(format_ui_error(exc), type="negative")

        _render_diag_result()
