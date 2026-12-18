"""Output Profiles (.output) SPA view supporting NGINX Instance Manager & NGINX One Console."""

from __future__ import annotations

from typing import Any, Callable

from nicegui import ui

from app.builder import build_and_validate_output
from app.github_sync import resync_entity_from_github
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    copy_to_clipboard,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_saved_redis_sidebar,
)

COMMON_NGINX_MODULES = [
    "ngx_http_js_module",
    "ngx_http_app_protect_module",
    "ngx_stream_js_module",
    "ngx_http_oidc_module",
    "ngx_http_acme_module",
]


def _default_output_form() -> dict[str, Any]:
    return {
        "id": "",
        "name": "",
        "description": "",
        "type": "nms",
        "synchronous": True,
        "nms_url": "https://nim.example.com",
        "nms_username": "admin",
        "nms_password": "changeme",
        "nms_instancegroup": "prod-edge-group",
        "nms_synctime": 0,
        "nms_timeout": 120,
        "nms_modules": ["ngx_http_js_module"],
        "n1_url": "https://console.nginxlab.net",
        "n1_namespace": "production",
        "n1_token": "api-token-placeholder",
        "n1_configsyncgroup": "edge-sync-group",
        "n1_synctime": 0,
        "n1_timeout": 120,
        "n1_modules": ["ngx_http_js_module"],
        "license_enabled": False,
        "license_endpoint": "product.connect.nginx.com",
        "license_token": "",
        "license_ssl_verify": True,
        "license_grace_period": False,
        "license_proxy": "",
        "license_proxy_username": "",
        "license_proxy_password": "",
    }


def render_output_profiles_view(
    store: RedisStore,
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    saved_container: Any | None = None,
) -> None:
    """Render the Output Profiles (.output) management and editor view."""
    form = _default_output_form()

    def _compile_current() -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": form["type"],
            "synchronous": bool(form["synchronous"]),
        }
        if form["type"] == "nms":
            payload["nms"] = {
                "url": form["nms_url"],
                "username": form["nms_username"],
                "password": form["nms_password"],
                "instancegroup": form["nms_instancegroup"],
                "synctime": int(form["nms_synctime"] or 0),
                "modules": list(form["nms_modules"] or []),
            }
        else:
            payload["nginxone"] = {
                "url": form["n1_url"],
                "namespace": form["n1_namespace"],
                "token": form["n1_token"],
                "configsyncgroup": form["n1_configsyncgroup"],
                "synctime": int(form["n1_synctime"] or 0),
                "modules": list(form["n1_modules"] or []),
            }

        if form["license_enabled"]:
            payload["license"] = {
                "_enabled": True,
                "endpoint": form["license_endpoint"],
                "token": form["license_token"],
                "ssl_verify": bool(form["license_ssl_verify"]),
                "grace_period": bool(form["license_grace_period"]),
                "proxy": form["license_proxy"],
                "proxy_username": form["license_proxy_username"],
                "proxy_password": form["license_proxy_password"],
            }
        return build_and_validate_output(payload)

    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    view_mode: dict[str, bool] = {"open": False}
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {"mounted": False, "editor_container": None, "preview": None}

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update({"mounted": False, "editor_container": None, "preview": None})
            return False
        if not shell_refs["mounted"]:
            right_pane.clear()
            with right_pane:
                page_title_bar(
                    title="Output Profiles",
                    subtitle="Configure NGINX Instance Manager (2.22+) and NGINX One Console targets, licensing, and GitOps sync intervals.",
                    icon="cloud_upload",
                )
                with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                    with ui.column().classes("flex-1 min-w-[320px] gap-4"):
                        shell_refs["editor_container"] = ui.column().classes("w-full gap-3")
                    with ui.column().classes("w-[380px] 2xl:w-[430px] max-xl:w-full shrink-0"):
                        shell_refs["preview"] = LiveJsonPanel(
                            title="Live Output Profile JSON",
                            is_dark_getter=is_dark_getter,
                            register_editor=register_editor,
                            height_class="h-[480px]",
                        )
            shell_refs["mounted"] = True
        return True

    def _on_add() -> None:
        form.clear()
        form.update(_default_output_form())
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        preview: LiveJsonPanel = shell_refs["preview"]
        ep = f"/api/v1/outputs/{form['id']}/declaration" if form["id"] else ""
        try:
            out_dict = _compile_current()
            preview.update_preview(payload=out_dict, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=ep)

    def _load_record(rec: dict[str, Any]) -> None:
        out = rec.get("output") or {}
        ui_meta = rec.get("ui_meta") or {}
        nms = out.get("nms") or {}
        n1 = out.get("nginxone") or {}
        lic = out.get("license")
        fallback_timeout = int(ui_meta.get("submission_timeout") or 120)
        form.update(
            {
                "id": rec["id"],
                "name": rec.get("name", ""),
                "description": rec.get("description", ""),
                "type": out.get("type", "nms"),
                "synchronous": bool(out.get("synchronous", True)),
                "nms_url": nms.get("url", "https://nim.example.com"),
                "nms_username": nms.get("username", ""),
                "nms_password": nms.get("password", ""),
                "nms_instancegroup": nms.get("instancegroup", ""),
                "nms_synctime": int(nms.get("synctime") or 0),
                "nms_timeout": int(ui_meta.get("nms_timeout") or fallback_timeout),
                "nms_modules": list(nms.get("modules") or []),
                "n1_url": n1.get("url", "https://console.nginxlab.net"),
                "n1_namespace": n1.get("namespace", ""),
                "n1_token": n1.get("token", ""),
                "n1_configsyncgroup": n1.get("configsyncgroup", ""),
                "n1_synctime": int(n1.get("synctime") or 0),
                "n1_timeout": int(ui_meta.get("nginxone_timeout") or fallback_timeout),
                "n1_modules": list(n1.get("modules") or []),
                "license_enabled": bool(lic),
                "license_endpoint": (lic or {}).get("endpoint", "product.connect.nginx.com"),
                "license_token": (lic or {}).get("token", ""),
                "license_ssl_verify": bool((lic or {}).get("ssl_verify", True)),
                "license_grace_period": bool((lic or {}).get("grace_period", False)),
                "license_proxy": (lic or {}).get("proxy", ""),
                "license_proxy_username": (lic or {}).get("proxy_username", ""),
                "license_proxy_password": (lic or {}).get("proxy_password", ""),
            }
        )
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _clone_record(rec: dict[str, Any]) -> None:
        fresh = store.get_output(rec["id"]) or rec
        _load_record(fresh)
        existing_names = [it.get("name", "") for it in store.list_outputs()]
        form["id"] = ""
        form["name"] = next_clone_name(
            fresh.get("name", ""),
            existing_names=existing_names,
            counters=get_clone_counters(saved_container),
            counter_key=f"output:{fresh['id']}",
        )
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()

    def _save_to_redis() -> None:
        if not str(form["name"]).strip():
            ui.notify("Profile name is required.", type="negative")
            return
        try:
            compiled = _compile_current()
            nms_timeout = max(1, int(form.get("nms_timeout") or 120))
            n1_timeout = max(1, int(form.get("n1_timeout") or 120))
            active_timeout = nms_timeout if form["type"] == "nms" else n1_timeout
            saved = store.save_output(
                name=form["name"],
                output_data=compiled,
                description=form["description"],
                ui_meta={
                    "nms_timeout": nms_timeout,
                    "nginxone_timeout": n1_timeout,
                    "submission_timeout": active_timeout,
                },
                output_id=form["id"] or None,
            )
            form["id"] = saved["id"]
            ui.notify(f"Saved output profile '{saved['name']}' ({saved['id'][:8]}...)", type="positive")
            _rebuild_saved_list()
            _rebuild_form_area()
            _refresh_preview()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _delete_record(oid: str) -> None:
        store.delete_output(oid)
        if form["id"] == oid:
            form["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify("Output profile deleted from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_form_area()
            _refresh_preview()
        on_data_changed()

    def _resync_record(oid: str) -> None:
        try:
            restored = resync_entity_from_github(store, entity_type="output", entity_id=oid)
            ui.notify(f"Resynced output profile '{restored['name']}' from GitHub.", type="positive")
            if view_mode["open"] and form.get("id") == oid:
                _load_record(restored)
            else:
                _rebuild_saved_list()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _rebuild_saved_list() -> None:
        try:
            items = store.list_outputs()
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="Output Profiles",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new Output Profile",
            )
            return

        def _output_delete_impact(rec: dict[str, Any]) -> dict[str, Any] | None:
            comps = store.find_compositions_using_output(rec["id"])
            if not comps:
                return None
            return {
                "warning_message": (
                    f"Output Profile '{rec['name']}' is referenced by {len(comps)} Full Composer entry/entries. "
                    "If this Output Profile is removed, all referencing Full Composer entries below will become invalid:"
                ),
                "dependents": [{"name": c["name"], "badge": "Full"} for c in comps],
            }

        gh_configured = store.has_github_profiles()
        gh_enabled = store.is_github_enabled()
        entries: list[dict[str, Any]] = []
        for item in items:
            out_type = (item.get("output") or {}).get("type", "nms")
            target_label = (
                f"NIM · {(item['output'].get('nms') or {}).get('url', '')}"
                if out_type == "nms"
                else f"NGINX One · {(item['output'].get('nginxone') or {}).get('namespace', '')}"
            )
            gs = item.get("git_sync") if (gh_configured and isinstance(item.get("git_sync"), dict)) else None
            has_remote_baseline = bool(gs and not gs.get("pending_push") and (gs.get("path") or gs.get("baseline")))
            entries.append(
                {
                    "title": item["name"],
                    "subtitle": target_label,
                    "type_badge": "NIM" if out_type == "nms" else "NGINX One",
                    "type_variant": "sky",
                    "is_selected": view_mode["open"] and item["id"] == form["id"],
                    "is_git_updated": bool(gs and gs.get("updated")),
                    "is_git_pending_push": bool(gs and gs.get("pending_push")),
                    "git_repo_label": f"{gs.get('repo_full_name', 'GitHub')}@{gs.get('branch', 'main')}" if gs else "",
                    "on_resync": (lambda oid=item["id"]: _resync_record(oid))
                    if (gh_enabled and has_remote_baseline)
                    else None,
                    "on_select": lambda r=item: _load_record(r),
                    "on_clone": lambda r=item: _clone_record(r),
                    "clone_tooltip": "Clone Output Profile",
                    "copy_endpoint": f"/api/v1/outputs/{item['id']}/declaration",
                    "delete_kind_label": "Output Profile",
                    "on_delete": lambda oid=item["id"]: _delete_record(oid),
                    "get_delete_impact": lambda r=item: _output_delete_impact(r),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="Output Profiles — select or click Add",
            entries=entries,
            empty_message="No output profiles saved yet. Click Add above to create one.",
            on_add=_on_add,
            add_tooltip="Add a new Output Profile",
        )

    def _rebuild_form_area() -> None:
        if not _ensure_right_pane() or shell_refs["editor_container"] is None:
            return
        editor_container = shell_refs["editor_container"]
        editor_container.clear()
        cur_out_rec = store.get_output(form["id"]) if form.get("id") else None
        with editor_container:
            if cur_out_rec:
                render_git_origin_banner(
                    cur_out_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "Output Profile",
                    cur_out_rec.get("name", ""),
                    lambda oid=cur_out_rec["id"]: _resync_record(oid),
                    can_resync=store.is_github_enabled(),
                )
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(
                        "Edit Output Profile" if form["id"] else "Create Output Profile"
                    ).classes("text-base font-semibold")
                    if form["id"]:
                        with ui.row().classes("items-center gap-1"):
                            nd_badge(f"ID: {form['id']}", variant="emerald", extra_classes="font-mono text-xs")
                            ui.button(
                                icon="content_copy",
                                on_click=lambda: copy_to_clipboard(form["id"], "Output ID copied"),
                            ).props("flat dense round size=xs")

                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Profile Name *",
                        placeholder="e.g. Production NIM Control Plane",
                        value=form["name"],
                        on_change=lambda e: form.update({"name": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Human-readable label stored in Redis for this Output Profile (e.g. Production NIM, Staging NGINX One)."
                    )
                    ui.input(
                        "Description",
                        value=form["description"],
                        on_change=lambda e: form.update({"description": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional summary of the target cluster or environment (e.g. EU-West Edge Instance Group)."
                    )

                ui.separator()

                # Target Control Plane & Execution Mode
                with ui.row().classes("w-full items-center justify-between gap-4 flex-wrap"):
                    with ui.column().classes("gap-1"):
                        ui.label("Target Control Plane").classes("text-xs font-semibold nd-muted")
                        def _on_type_change(e: Any) -> None:
                            form["type"] = e.value
                            _rebuild_form_area()
                            _refresh_preview()

                        ui.toggle(
                            {
                                "nms": "NGINX Instance Manager",
                                "nginxone": "NGINX One Console",
                            },
                            value=form["type"],
                            on_change=_on_type_change,
                        ).props("no-caps unelevated toggle-color=primary").tooltip(
                            "Select which F5 NGINX control plane receives the generated configuration: NIM 2.22+ or SaaS NGINX One Console."
                        )

                    ui.switch(
                        "Synchronous Execution",
                        value=form["synchronous"],
                        on_change=lambda e: (form.update({"synchronous": bool(e.value)}), _refresh_preview()),
                    ).tooltip(
                        "True: wait for control-plane deployment completion (HTTP 200). False: enqueue PATCH requests asynchronously in Redis (HTTP 202)."
                    )

                # Control-Plane Specific Parameters
                if form["type"] == "nms":
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        ui.label("NGINX Instance Manager Settings").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "NIM Base URL *",
                                placeholder="https://nim.example.com",
                                value=form["nms_url"],
                                on_change=lambda e: (form.update({"nms_url": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Base HTTP(S) URL of NGINX Instance Manager without trailing API path (e.g. https://nim.example.com or https://10.0.1.20:443)."
                            )
                            ui.input(
                                "Instance Group",
                                placeholder="prod-apigw",
                                value=form["nms_instancegroup"],
                                on_change=lambda e: (form.update({"nms_instancegroup": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Target NIM Instance Group name to publish NGINX configurations to (e.g. prod-edge-group)."
                            )

                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "Username",
                                value=form["nms_username"],
                                on_change=lambda e: (form.update({"nms_username": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "NGINX Instance Manager username with permission to publish configurations (e.g. admin)."
                            )
                            ui.input(
                                "Password",
                                password=True,
                                password_toggle_button=True,
                                value=form["nms_password"],
                                on_change=lambda e: (form.update({"nms_password": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Password for the NGINX Instance Manager user account."
                            )
                            ui.number(
                                "GitOps Sync Interval (s)",
                                min=0,
                                step=10,
                                value=form["nms_synctime"],
                                on_change=lambda e: (
                                    form.update({"nms_synctime": int(e.value or 0)}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Polling interval in seconds to re-sync remote Source-of-Truth URLs (OpenAPI, WAF, TLS). Set to 0 (default) to disable periodic polling (e.g. 0, 30, 60)."
                            )
                            ui.number(
                                "Submission Timeout (s)",
                                min=5,
                                step=10,
                                value=form["nms_timeout"],
                                on_change=lambda e: form.update({"nms_timeout": max(1, int(e.value or 120))}),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "UI-internal timeout in seconds before giving up when pushing a full declaration to NGINX Instance Manager (increase e.g. to 120–300s when compiling WAF policies; excluded from declarative JSON)."
                            )

                        ui.select(
                            options=COMMON_NGINX_MODULES,
                            label="Dynamic NGINX Modules",
                            multiple=True,
                            value=form["nms_modules"],
                            new_value_mode="add-unique",
                            on_change=lambda e: (form.update({"nms_modules": list(e.value or [])}), _refresh_preview()),
                        ).props("outlined dense use-chips").classes("w-full").tooltip(
                            "Dynamic modules loaded in nginx.conf via load_module (e.g. ngx_http_js_module for body validation, ngx_http_app_protect_module for F5 WAF)."
                        )
                else:
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        ui.label("NGINX One Console Settings").classes("text-xs font-bold uppercase tracking-wider text-sky-500")
                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "NGINX One Console URL *",
                                placeholder="https://console.nginxlab.net",
                                value=form["n1_url"],
                                on_change=lambda e: (form.update({"n1_url": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Base HTTPS URL of F5 NGINX One Console (e.g. https://console.nginxlab.net or https://tenant.console.ves.volterra.io)."
                            )
                            ui.input(
                                "Namespace",
                                placeholder="production",
                                value=form["n1_namespace"],
                                on_change=lambda e: (form.update({"n1_namespace": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("w-56").tooltip(
                                "NGINX One namespace containing your Config Sync Group (e.g. default, production)."
                            )

                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "Config Sync Group",
                                placeholder="edge-sync-group",
                                value=form["n1_configsyncgroup"],
                                on_change=lambda e: (form.update({"n1_configsyncgroup": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Target NGINX One Config Sync Group name where configurations are pushed (e.g. edge-sync-group)."
                            )
                            ui.input(
                                "API Authentication Token",
                                password=True,
                                password_toggle_button=True,
                                value=form["n1_token"],
                                on_change=lambda e: (form.update({"n1_token": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "NGINX One Console API token used for Bearer authentication against the SaaS API."
                            )
                            ui.number(
                                "GitOps Sync Interval (s)",
                                min=0,
                                step=10,
                                value=form["n1_synctime"],
                                on_change=lambda e: (
                                    form.update({"n1_synctime": int(e.value or 0)}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Polling interval in seconds to re-sync remote Source-of-Truth URLs (OpenAPI, WAF, TLS). Set to 0 (default) to disable periodic polling (e.g. 0, 30, 60)."
                            )
                            ui.number(
                                "Submission Timeout (s)",
                                min=5,
                                step=10,
                                value=form["n1_timeout"],
                                on_change=lambda e: form.update({"n1_timeout": max(1, int(e.value or 120))}),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "UI-internal timeout in seconds before giving up when pushing a full declaration to NGINX One Console (increase e.g. to 120–300s when compiling WAF policies; excluded from declarative JSON)."
                            )

                        ui.select(
                            options=COMMON_NGINX_MODULES,
                            label="Dynamic NGINX Modules",
                            multiple=True,
                            value=form["n1_modules"],
                            new_value_mode="add-unique",
                            on_change=lambda e: (form.update({"n1_modules": list(e.value or [])}), _refresh_preview()),
                        ).props("outlined dense use-chips").classes("w-full").tooltip(
                            "Dynamic modules loaded in nginx.conf via load_module (e.g. ngx_http_js_module, ngx_http_oidc_module)."
                        )

                # NGINX Plus Subscription Licensing
                with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                    def _toggle_license(e: Any) -> None:
                        form["license_enabled"] = bool(e.value)
                        _rebuild_form_area()
                        _refresh_preview()

                    ui.switch(
                        "Configure NGINX Plus Subscription Reporting",
                        value=form["license_enabled"],
                        on_change=_toggle_license,
                    ).tooltip(
                        "Enable NGINX Plus R33+ mgmt block licensing and usage reporting settings."
                    )
                    if form["license_enabled"]:
                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "Reporting Endpoint",
                                value=form["license_endpoint"],
                                on_change=lambda e: (form.update({"license_endpoint": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "FQDN(:port) of F5 licensing endpoint or NIM usage receiver (e.g. product.connect.nginx.com or nim.internal:443)."
                            )
                            ui.input(
                                "JWT License Token",
                                password=True,
                                password_toggle_button=True,
                                value=form["license_token"],
                                on_change=lambda e: (form.update({"license_token": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "NGINX Plus subscription JWT string or Base64-encoded license token (e.g. eyJhbGciOiJFUzI1NiIs...)."
                            )

                        with ui.row().classes("w-full gap-3 items-center"):
                            ui.checkbox(
                                "Verify TLS",
                                value=form["license_ssl_verify"],
                                on_change=lambda e: (
                                    form.update({"license_ssl_verify": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip(
                                "Validate the TLS server certificate of the usage reporting endpoint (recommended: enabled)."
                            )
                            ui.checkbox(
                                "180-Day Grace Period",
                                value=form["license_grace_period"],
                                on_change=lambda e: (
                                    form.update({"license_grace_period": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip(
                                "Enable offline reporting grace period if NGINX Plus temporarily loses connectivity to the license endpoint."
                            )

                        with ui.row().classes("w-full gap-3"):
                            ui.input(
                                "Forward Proxy (IP:port or FQDN:port)",
                                value=form["license_proxy"],
                                on_change=lambda e: (form.update({"license_proxy": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Optional HTTP proxy for outbound license reporting traffic (e.g. proxy.corp.internal:3128 or 10.0.0.50:8080)."
                            )
                            ui.input(
                                "Proxy Username",
                                value=form["license_proxy_username"],
                                on_change=lambda e: (
                                    form.update({"license_proxy_username": e.value}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Optional username if the forward proxy requires authentication (e.g. svc-nginx)."
                            )
                            ui.input(
                                "Proxy Password",
                                password=True,
                                password_toggle_button=True,
                                value=form["license_proxy_password"],
                                on_change=lambda e: (
                                    form.update({"license_proxy_password": e.value}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Optional password for forward proxy authentication."
                            )

                with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                    if form["id"]:
                        ui.button(
                            "Save as Copy",
                            icon="content_copy",
                            on_click=lambda: (form.update({"id": "", "name": f"{form['name']} (Copy)"}), _save_to_redis()),
                        ).props("outline no-caps")
                    ui.button(
                        "Update in Redis" if form["id"] else "Save Output Profile to Redis",
                        icon="save",
                        on_click=_save_to_redis,
                    ).props("unelevated no-caps color=primary")

    _rebuild_saved_list()
