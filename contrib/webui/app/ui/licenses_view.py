"""NGINX Licenses (.output.license) SPA view — strictly persisted in local Redis and never pushed to GitHub."""

from __future__ import annotations

import json
from typing import Any, Callable

from nicegui import ui

from app.builder import build_and_validate_license
from app.license_inspector import (
    build_sample_nginx_license_jwt,
    get_license_record_expiry_status,
    inspect_nginx_license_jwt,
)
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_saved_redis_sidebar,
)

SAMPLE_NGINX_LICENSE_JWT = build_sample_nginx_license_jwt()


def _default_license_form() -> dict[str, Any]:
    return {
        "id": "",
        "name": "",
        "description": "",
        "endpoint": "product.connect.nginx.com",
        "token": "",
        "ssl_verify": True,
        "grace_period": False,
        "proxy": "",
        "proxy_username": "",
        "proxy_password": "",
    }


def _render_jwt_info_panel(container: Any, jwt_info: dict[str, Any]) -> None:
    """Populate *container* with decoded NGINX Plus JWT metadata and ``f5_sat`` expiration date."""
    container.clear()
    with container:
        if not jwt_info.get("has_token"):
            with ui.row().classes(
                "w-full items-center gap-2 rounded-lg border border-slate-400/25 bg-slate-500/5 px-3 py-2 text-xs nd-muted"
            ):
                ui.icon("info_outline", size="16px").classes("text-sky-500 shrink-0")
                ui.label(
                    "No JWT token entered — when omitted, an existing /etc/nginx/license.jwt on the NGINX instance is preserved untouched."
                ).classes("leading-relaxed")
            return

        if not jwt_info.get("valid_jwt"):
            with ui.column().classes(
                "w-full rounded-lg border border-red-500/45 bg-red-500/10 px-3.5 py-2.5 gap-1 nd-license-jwt-invalid"
            ):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("cancel", size="16px").classes("text-red-500 shrink-0")
                    ui.label("Invalid NGINX JWT License — Profile Errored (Cannot Save)").classes(
                        "text-xs font-bold text-red-600 dark:text-red-300"
                    )
                ui.label(str(jwt_info.get("error") or "Unable to decode NGINX JWT token.")).classes(
                    "text-xs text-red-600 dark:text-red-300 font-mono break-all"
                )
            return

        exp_state = str(jwt_info.get("expiry_status") or "no_expiry")
        days_rem = jwt_info.get("days_remaining")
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
        elif exp_state == "valid":
            badge_txt = f"Valid ({days_rem}d left)"
            badge_var = "emerald"
            hdr_icon = "verified"
            hdr_col = "text-emerald-500"
        else:
            badge_txt = "Valid JWT"
            badge_var = "sky"
            hdr_icon = "verified"
            hdr_col = "text-sky-500"

        with ui.column().classes(
            "w-full rounded-lg border border-slate-400/25 bg-slate-500/5 p-3.5 gap-2 nd-license-jwt-info"
        ):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon(hdr_icon, size="16px").classes(f"{hdr_col} shrink-0")
                    ui.label("NGINX JWT License Information").classes("text-xs font-bold uppercase tracking-wider")
                with ui.row().classes("items-center gap-1.5"):
                    nd_badge(badge_txt, variant=badge_var, extra_classes="text-[11px] font-mono")
                    if jwt_info.get("f5_order_type"):
                        nd_badge(
                            str(jwt_info["f5_order_type"]),
                            variant="sky",
                            extra_classes="text-[11px] font-mono",
                        )
                    if jwt_info.get("alg"):
                        nd_badge(str(jwt_info["alg"]), variant="neutral", extra_classes="text-[11px] font-mono")

            def _kv_row(label_txt: str, value_txt: str, highlight: bool = False) -> None:
                if not value_txt:
                    return
                with ui.row().classes("w-full items-baseline gap-2 no-wrap text-xs"):
                    ui.label(f"{label_txt}:").classes("w-36 shrink-0 font-semibold nd-muted")
                    val_cls = "font-mono text-[11px] break-all flex-1"
                    if highlight:
                        val_cls += " font-bold"
                    ui.label(value_txt).classes(val_cls)

            exp_epoch = jwt_info.get("expiration_epoch")
            exp_claim = jwt_info.get("expiration_claim") or "f5_sat"
            if jwt_info.get("expiration_date") and exp_epoch is not None:
                _kv_row(
                    f"Expiration ({exp_claim})",
                    f"{jwt_info['expiration_date']}  (@{exp_epoch})",
                    highlight=True,
                )
            iat_epoch = jwt_info.get("issued_at_epoch")
            if jwt_info.get("issued_at_date") and iat_epoch is not None:
                _kv_row("Issued At (iat)", f"{jwt_info['issued_at_date']}  (@{iat_epoch})")
            _kv_row("Subscription (sub)", str(jwt_info.get("sub") or ""))
            _kv_row("Issuer (iss)", str(jwt_info.get("iss") or ""))
            _kv_row("Audience (aud)", str(jwt_info.get("aud") or ""))
            _kv_row("Order Type", str(jwt_info.get("f5_order_type") or ""))
            _kv_row("Token ID (jti)", str(jwt_info.get("jti") or ""))

            claims_obj = jwt_info.get("claims") or {}
            if claims_obj:
                with ui.expansion("Decoded JWT Payload JSON", icon="data_object").classes(
                    "w-full text-xs nd-muted mt-0.5"
                ):
                    ui.label(json.dumps(claims_obj, indent=2)).classes(
                        "w-full rounded-lg bg-slate-950/85 text-slate-100 px-3 py-2 text-[11px] font-mono "
                        "whitespace-pre-wrap break-all"
                    )


def render_licenses_view(
    store: RedisStore,
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    saved_container: Any | None = None,
) -> None:
    """Render the NGINX Licenses (.output.license) master-detail management view."""
    form = _default_license_form()

    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    view_mode: dict[str, bool] = {"open": False}
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {
        "mounted": False,
        "editor_container": None,
        "preview": None,
        "save_btn": None,
        "header_status": None,
        "jwt_info_box": None,
    }

    def _compile_current() -> dict[str, Any]:
        return build_and_validate_license(
            {
                "endpoint": form["endpoint"],
                "token": form["token"],
                "ssl_verify": bool(form["ssl_verify"]),
                "grace_period": bool(form["grace_period"]),
                "proxy": form["proxy"],
                "proxy_username": form["proxy_username"],
                "proxy_password": form["proxy_password"],
            },
            strict_jwt=True,
        )

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update(
                {
                    "mounted": False,
                    "editor_container": None,
                    "preview": None,
                    "save_btn": None,
                    "header_status": None,
                    "jwt_info_box": None,
                }
            )
            return False
        if not shell_refs["mounted"]:
            right_pane.clear()
            with right_pane:
                page_title_bar(
                    title="NGINX Licenses",
                    subtitle="Manage NGINX Plus R33+ JWT subscription licenses and usage reporting (.output.license) — stored strictly in local Redis and never pushed to GitHub.",
                    icon="workspace_premium",
                )
                with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                    with ui.column().classes("flex-1 min-w-[320px] gap-4"):
                        shell_refs["editor_container"] = ui.column().classes("w-full gap-3")
                    with ui.column().classes("w-[380px] 2xl:w-[430px] max-xl:w-full shrink-0"):
                        shell_refs["preview"] = LiveJsonPanel(
                            title="License Snippet (.output.license)",
                            is_dark_getter=is_dark_getter,
                            register_editor=register_editor,
                            height_class="h-[460px]",
                        )
            shell_refs["mounted"] = True
        return True

    def _sync_jwt_validity() -> None:
        jwt_res = inspect_nginx_license_jwt(str(form.get("token") or ""))
        info_box = shell_refs.get("jwt_info_box")
        if info_box is not None:
            _render_jwt_info_panel(info_box, jwt_res)

        is_err = bool(jwt_res.get("has_token") and not jwt_res.get("valid_jwt"))
        hdr_box = shell_refs.get("header_status")
        if hdr_box is not None:
            hdr_box.clear()
            if is_err:
                with hdr_box:
                    nd_badge(
                        "Invalid JWT",
                        variant="red",
                        extra_classes="text-xs font-semibold nd-license-invalid-badge",
                    )
        save_btn = shell_refs.get("save_btn")
        if save_btn is not None:
            if is_err:
                save_btn.disable()
            else:
                save_btn.enable()

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        _sync_jwt_validity()
        preview: LiveJsonPanel = shell_refs["preview"]
        ep = f"/api/v1/licenses/{form['id']}/declaration" if form["id"] else ""
        try:
            lic_dict = _compile_current()
            preview.update_preview(payload=lic_dict, error=None, endpoint_url=ep)
        except Exception as exc:
            draft = {
                "endpoint": str(form.get("endpoint") or "product.connect.nginx.com").strip()
                or "product.connect.nginx.com",
                "token": str(form.get("token") or "").strip(),
                "ssl_verify": bool(form.get("ssl_verify", True)),
                "grace_period": bool(form.get("grace_period", False)),
                "proxy": str(form.get("proxy") or "").strip(),
                "proxy_username": str(form.get("proxy_username") or "").strip(),
                "proxy_password": str(form.get("proxy_password") or ""),
            }
            preview.update_preview(payload=draft, error=str(exc), endpoint_url=ep)

    def _on_add() -> None:
        form.clear()
        form.update(_default_license_form())
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _load_record(rec: dict[str, Any]) -> None:
        fresh = store.get_license(rec["id"]) or rec
        data = fresh.get("data") or {}
        form.clear()
        form.update(
            {
                "id": fresh["id"],
                "name": fresh.get("name", ""),
                "description": fresh.get("description", ""),
                "endpoint": data.get("endpoint", "product.connect.nginx.com"),
                "token": data.get("token", ""),
                "ssl_verify": bool(data.get("ssl_verify", True)),
                "grace_period": bool(data.get("grace_period", False)),
                "proxy": data.get("proxy", ""),
                "proxy_username": data.get("proxy_username", ""),
                "proxy_password": data.get("proxy_password", ""),
            }
        )
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _clone_record(rec: dict[str, Any]) -> None:
        fresh = store.get_license(rec["id"]) or rec
        _load_record(fresh)
        existing_names = [it.get("name", "") for it in store.list_licenses()]
        form["id"] = ""
        form["name"] = next_clone_name(
            fresh.get("name", ""),
            existing_names=existing_names,
            counters=get_clone_counters(saved_container),
            counter_key=f"license:{fresh['id']}",
        )
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _save_to_redis(as_copy: bool = False) -> None:
        if not str(form["name"]).strip():
            ui.notify("License name is required.", type="negative")
            return
        try:
            compiled = _compile_current()
            target_id = None if as_copy else (form["id"] or None)
            target_name = f"{form['name']} (Copy)" if as_copy else form["name"]
            is_update = target_id is not None
            saved = store.save_license(
                name=target_name,
                data=compiled,
                description=form["description"],
                license_id=target_id,
            )
            form["id"] = saved["id"]
            form["name"] = saved["name"]
            form["token"] = saved["data"].get("token", "")
            verb = "Updated" if is_update else "Saved"
            ui.notify(f"{verb} NGINX License '{saved['name']}' in local Redis", type="positive")
            _rebuild_saved_list()
            _rebuild_form_area()
            _refresh_preview()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _delete_record(lid: str) -> None:
        store.delete_license(lid)
        if form["id"] == lid:
            form["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify("NGINX License deleted from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_form_area()
            _refresh_preview()
        on_data_changed()

    def _get_license_delete_impact(lic_name: str) -> dict[str, Any] | None:
        refs = store.find_compositions_using_license(lic_name)
        if not refs:
            return None
        return {
            "warning_message": (
                f"This NGINX License is referenced by {len(refs)} Full Composer(s). "
                "If removed, all listed Full Composers will become invalid:"
            ),
            "dependents": [{"badge": "Full", "name": str(c.get("name") or c["id"])} for c in refs],
        }

    def _rebuild_saved_list() -> None:
        try:
            items = store.list_licenses()
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="NGINX Licenses — Redis only",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new NGINX License",
            )
            return

        entries: list[dict[str, Any]] = []
        for it in items:
            lid = it["id"]
            lname = it.get("name", "")
            ldata = it.get("data") or {}
            ep_host = str(ldata.get("endpoint") or "product.connect.nginx.com")
            jwt_status = get_license_record_expiry_status(it)
            status_icon: dict[str, str] | None = None
            exp_note = ""
            if jwt_status:
                if not jwt_status.get("valid_jwt"):
                    status_icon = {
                        "icon": "cancel",
                        "classes": "text-red-500 shrink-0 nd-license-expired-icon",
                        "tooltip": f"Invalid JWT license token: {jwt_status.get('error', '')}",
                    }
                elif jwt_status.get("expiry_status") == "expired":
                    status_icon = {
                        "icon": "cancel",
                        "classes": "text-red-500 shrink-0 nd-license-expired-icon",
                        "tooltip": f"Expired NGINX License ({jwt_status.get('expiration_date', '')})",
                    }
                    exp_note = f"Expired ({jwt_status.get('expiration_date', '')})"
                elif jwt_status.get("expiry_status") == "expiring_soon":
                    d_rem = jwt_status.get("days_remaining", 0)
                    status_icon = {
                        "icon": "error",
                        "classes": "text-amber-500 shrink-0 nd-license-expiring-icon",
                        "tooltip": f"NGINX License expires in {d_rem} day(s) ({jwt_status.get('expiration_date', '')})",
                    }
                    exp_note = f"Expires in {d_rem}d"
                elif jwt_status.get("expiration_date"):
                    exp_note = f"Exp: {jwt_status['expiration_date']}"

            desc_txt = str(it.get("description") or "").strip()
            parts_sub = [p for p in (ep_host, exp_note, desc_txt) if p]
            entries.append(
                {
                    "title": lname,
                    "subtitle": " · ".join(parts_sub),
                    "type_badge": "JWT" if ldata.get("token") else "Endpoint",
                    "type_variant": "emerald" if ldata.get("token") else "sky",
                    "status_icon": status_icon,
                    "is_selected": view_mode["open"] and lid == form.get("id"),
                    "on_select": lambda r=it: _load_record(r),
                    "on_clone": lambda r=it: _clone_record(r),
                    "clone_tooltip": "Clone NGINX License",
                    "copy_endpoint": f"/api/v1/licenses/{lid}/declaration",
                    "delete_kind_label": "NGINX License",
                    "get_delete_impact": lambda nm=lname: _get_license_delete_impact(nm),
                    "on_delete": lambda item_id=lid: _delete_record(item_id),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="NGINX Licenses (Redis only) — select or click Add",
            entries=entries,
            empty_message="No NGINX Licenses in Redis yet. Click Add above to configure an NGINX Plus JWT license.",
            on_add=_on_add,
            add_tooltip="Add a new NGINX License",
        )

    def _rebuild_form_area() -> None:
        if not _ensure_right_pane() or shell_refs["editor_container"] is None:
            return
        editor_container = shell_refs["editor_container"]
        editor_container.clear()
        with editor_container:
            with ui.row().classes(
                "w-full items-center gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/5 px-3.5 py-2"
            ):
                ui.icon("lock", size="16px").classes("text-emerald-500 shrink-0")
                nd_badge("Redis Only · Never Pushed to GitHub", variant="emerald", extra_classes="text-[11px]")
                ui.label(
                    "NGINX Plus JWT licenses strictly reside in local Redis. Full Composers reference licenses by name only."
                ).classes("text-xs nd-muted")

            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("Edit NGINX License" if form["id"] else "Create NGINX License").classes(
                        "text-sm font-bold"
                    )
                    with ui.row().classes("items-center gap-1.5"):
                        shell_refs["header_status"] = ui.row().classes("items-center gap-1")
                        if form["id"]:
                            nd_badge(f"ID: {form['id']}", variant="emerald", extra_classes="font-mono text-xs")

                with ui.row().classes("w-full gap-3 flex-wrap"):
                    ui.input(
                        "License Name *",
                        placeholder="e.g. Prod NGINX Plus Subscription",
                        value=form["name"],
                        on_change=lambda e: form.update({"name": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                        "Unique descriptive name for this NGINX License (referenced by name in Saved & Full Composer)."
                    )
                    ui.input(
                        "Description",
                        placeholder="Optional subscription tier, renewal contact, or environment notes",
                        value=form["description"],
                        on_change=lambda e: form.update({"description": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                        "Optional description stored in Redis metadata (excluded from declarative JSON)."
                    )

                # JWT Token + Live Expiration Inspector
                with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        ui.label("NGINX Plus JWT License Token (.output.license.token)").classes(
                            "text-xs font-bold uppercase tracking-wider text-emerald-500"
                        )
                        ui.button(
                            "Load Sample JWT",
                            icon="auto_fix_high",
                            on_click=lambda: (
                                form.update({"token": SAMPLE_NGINX_LICENSE_JWT}),
                                _rebuild_form_area(),
                                _refresh_preview(),
                            ),
                        ).props("flat dense no-caps size=xs color=primary").tooltip(
                            "Populate a sample NGINX Plus R33+ JWT token to preview live claim & expiration decoding."
                        )

                    ui.textarea(
                        "JWT License Token",
                        placeholder="Paste NGINX Plus license.jwt token (eyJhbGciOiJFUzI1NiIs...)",
                        value=form["token"],
                        on_change=lambda e: (form.update({"token": e.value}), _refresh_preview()),
                    ).props("outlined dense rows=3").classes("w-full font-mono text-xs").tooltip(
                        "NGINX Plus subscription JWT token (.output.license.token). Automatically parsed on paste to display expiration date from f5_sat."
                    )

                    shell_refs["jwt_info_box"] = ui.column().classes("w-full gap-1")

                # Reporting Endpoint, TLS, Grace Period & Forward Proxy (.output.license)
                with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                    ui.label("Usage Reporting & Proxy Settings (.output.license)").classes(
                        "text-xs font-bold uppercase tracking-wider text-emerald-500"
                    )
                    ui.input(
                        "Reporting Endpoint",
                        placeholder="product.connect.nginx.com",
                        value=form["endpoint"],
                        on_change=lambda e: (form.update({"endpoint": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("w-full").tooltip(
                        "Usage reporting endpoint FQDN/IP (.output.license.endpoint, defaults to product.connect.nginx.com or NGINX Instance Manager)."
                    )

                    with ui.row().classes("w-full gap-4 items-center flex-wrap"):
                        ui.checkbox(
                            "Verify TLS (ssl_verify)",
                            value=form["ssl_verify"],
                            on_change=lambda e: (
                                form.update({"ssl_verify": bool(e.value)}),
                                _refresh_preview(),
                            ),
                        ).tooltip(
                            "Validate the TLS certificate of the usage reporting endpoint (.output.license.ssl_verify, default: true)."
                        )
                        ui.checkbox(
                            "180-Day Grace Period (grace_period)",
                            value=form["grace_period"],
                            on_change=lambda e: (
                                form.update({"grace_period": bool(e.value)}),
                                _refresh_preview(),
                            ),
                        ).tooltip(
                            "Enable the 180-day usage reporting grace period (.output.license.grace_period, default: false)."
                        )

                    with ui.row().classes("w-full gap-3 flex-wrap"):
                        ui.input(
                            "Forward Proxy (IP:port or FQDN:port)",
                            placeholder="proxy.corp.internal:3128",
                            value=form["proxy"],
                            on_change=lambda e: (form.update({"proxy": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                            "Optional explicit forward proxy for outbound license reporting (.output.license.proxy)."
                        )
                        ui.input(
                            "Proxy Username",
                            value=form["proxy_username"],
                            on_change=lambda e: (form.update({"proxy_username": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("w-44").tooltip(
                            "Optional forward proxy authentication username (.output.license.proxy_username)."
                        )
                        ui.input(
                            "Proxy Password",
                            password=True,
                            password_toggle_button=True,
                            value=form["proxy_password"],
                            on_change=lambda e: (form.update({"proxy_password": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("w-44").tooltip(
                            "Optional forward proxy authentication password (.output.license.proxy_password)."
                        )

                with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                    if form["id"]:
                        ui.button(
                            "Save as Copy",
                            icon="content_copy",
                            on_click=lambda: _save_to_redis(as_copy=True),
                        ).props("outline no-caps")
                    shell_refs["save_btn"] = ui.button(
                        "Update License in Redis" if form["id"] else "Save License to Redis",
                        icon="save",
                        on_click=lambda: _save_to_redis(as_copy=False),
                    ).props("unelevated no-caps color=primary")

    _rebuild_saved_list()
