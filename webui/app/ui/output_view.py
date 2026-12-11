"""Output Profiles (.output) SPA view supporting NGINX Instance Manager & NGINX One Console."""

from __future__ import annotations

from typing import Any, Callable

from nicegui import ui

from app.builder import build_and_validate_output
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    confirm_delete_dialog,
    copy_to_clipboard,
    format_ui_error,
    nd_badge,
    page_title_bar,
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
        "name": "Production NIM Control Plane",
        "description": "Primary NGINX Instance Manager target",
        "type": "nms",
        "synchronous": True,
        "nms_url": "https://nim.example.com",
        "nms_username": "admin",
        "nms_password": "changeme",
        "nms_instancegroup": "prod-edge-group",
        "nms_synctime": 0,
        "nms_modules": ["ngx_http_js_module"],
        "n1_url": "https://console.nginxlab.net",
        "n1_namespace": "production",
        "n1_token": "api-token-placeholder",
        "n1_configsyncgroup": "edge-sync-group",
        "n1_synctime": 0,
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

    def _reset_new() -> None:
        form.update(_default_output_form())
        _rebuild_form_area()
        _refresh_preview()

    page_title_bar(
        title="Output Profiles (.output)",
        subtitle="Configure NGINX Instance Manager (2.22+) and NGINX One Console targets, licensing, and GitOps sync intervals.",
        icon="cloud_upload",
        actions=lambda: ui.button(
            "New Output Profile",
            icon="add",
            on_click=_reset_new,
        ).props("unelevated no-caps color=primary dense").classes("px-3"),
    )

    with ui.row().classes("w-full items-start gap-5 no-wrap max-lg:flex-wrap"):
        # Left / Center: Saved Profiles + Form Builder
        with ui.column().classes("flex-1 min-w-[360px] gap-4"):
            saved_container = ui.column().classes("w-full gap-2")
            editor_container = ui.column().classes("w-full gap-3")

        # Right: Live .output JSON Preview
        with ui.column().classes("w-[430px] max-lg:w-full shrink-0"):
            preview = LiveJsonPanel(
                title="Live .output JSON",
                is_dark_getter=is_dark_getter,
                register_editor=register_editor,
                height_class="h-[480px]",
            )

    def _refresh_preview() -> None:
        ep = f"/api/v1/outputs/{form['id']}/declaration" if form["id"] else ""
        try:
            out_dict = _compile_current()
            preview.update_preview(payload=out_dict, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=ep)

    def _load_record(rec: dict[str, Any]) -> None:
        out = rec.get("output") or {}
        nms = out.get("nms") or {}
        n1 = out.get("nginxone") or {}
        lic = out.get("license")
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
                "nms_modules": list(nms.get("modules") or []),
                "n1_url": n1.get("url", "https://console.nginxlab.net"),
                "n1_namespace": n1.get("namespace", ""),
                "n1_token": n1.get("token", ""),
                "n1_configsyncgroup": n1.get("configsyncgroup", ""),
                "n1_synctime": int(n1.get("synctime") or 0),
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
        _rebuild_form_area()
        _refresh_preview()

    def _save_to_redis() -> None:
        if not str(form["name"]).strip():
            ui.notify("Profile name is required.", type="negative")
            return
        try:
            compiled = _compile_current()
            saved = store.save_output(
                name=form["name"],
                output_data=compiled,
                description=form["description"],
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
        ui.notify("Output profile deleted from Redis.", type="info")
        _rebuild_saved_list()
        _rebuild_form_area()
        _refresh_preview()
        on_data_changed()

    def _rebuild_saved_list() -> None:
        saved_container.clear()
        with saved_container:
            try:
                items = store.list_outputs()
            except Exception as exc:
                ui.label(f"Redis unavailable: {exc}").classes("text-xs text-red-400")
                return

            with ui.card().classes("nd-card w-full p-4 gap-2"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Saved Output Profiles in Redis ({len(items)})").classes("text-sm font-semibold")
                    ui.label("Click a profile to edit or copy its REST endpoint").classes("text-xs nd-muted")

                if not items:
                    ui.label(
                        "No output profiles saved yet. Configure NGINX Instance Manager or NGINX One Console below and click Save to Redis."
                    ).classes("text-xs nd-muted py-2")
                else:
                    for item in items:
                        is_selected = item["id"] == form["id"]
                        out_type = (item.get("output") or {}).get("type", "nms")
                        target_label = (
                            f"NIM · {(item['output'].get('nms') or {}).get('url', '')}"
                            if out_type == "nms"
                            else f"NGINX One · {(item['output'].get('nginxone') or {}).get('namespace', '')}"
                        )
                        border_cls = "border-emerald-500/60" if is_selected else ""
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3 py-2 gap-2 {border_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click", lambda _, rec=item: _load_record(rec)
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(item["name"]).classes("text-sm font-semibold")
                                    nd_badge(
                                        "NIM" if out_type == "nms" else "NGINX One",
                                        variant="emerald" if out_type == "nms" else "sky",
                                        extra_classes="text-[10px]",
                                    )
                                    if not item["output"].get("synchronous", True):
                                        nd_badge("Async Queue", variant="amber", extra_classes="text-[10px]")
                                ui.label(f"ID: {item['id']}  ·  {target_label}").classes("text-[11px] font-mono nd-muted")

                            with ui.row().classes("items-center gap-1"):
                                ep_path = f"/api/v1/outputs/{item['id']}/declaration"
                                ui.button(
                                    icon="link",
                                    on_click=lambda _, p=ep_path: copy_to_clipboard(p, f"Copied {p}"),
                                ).props("flat dense round size=sm").tooltip(f"Copy REST endpoint: {ep_path}")
                                ui.button(
                                    icon="edit",
                                    on_click=lambda _, rec=item: _load_record(rec),
                                ).props("flat dense round size=sm").tooltip("Load into editor")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, oid=item["id"], nm=item["name"]: confirm_delete_dialog(
                                        "Output Profile",
                                        nm,
                                        lambda: _delete_record(oid),
                                    ),
                                ).props("flat dense round size=sm color=negative").tooltip("Delete from Redis")

    def _rebuild_form_area() -> None:
        editor_container.clear()
        with editor_container:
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
                        ui.label("Target Control Plane (.output.type)").classes("text-xs font-semibold nd-muted")
                        def _on_type_change(e: Any) -> None:
                            form["type"] = e.value
                            _rebuild_form_area()
                            _refresh_preview()

                        ui.toggle(
                            {
                                "nms": "NGINX Instance Manager (nms)",
                                "nginxone": "NGINX One Console (nginxone)",
                            },
                            value=form["type"],
                            on_change=_on_type_change,
                        ).props("no-caps unelevated toggle-color=primary").tooltip(
                            "Select which F5 NGINX control plane receives the generated configuration: NIM 2.22+ ('nms') or SaaS NGINX One Console ('nginxone')."
                        )

                    ui.switch(
                        "Synchronous Execution (.output.synchronous)",
                        value=form["synchronous"],
                        on_change=lambda e: (form.update({"synchronous": bool(e.value)}), _refresh_preview()),
                    ).tooltip(
                        "True: wait for control-plane deployment completion (HTTP 200). False: enqueue PATCH requests asynchronously in Redis (HTTP 202)."
                    )

                # Control-Plane Specific Parameters
                if form["type"] == "nms":
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        ui.label("NGINX Instance Manager Settings (.output.nms)").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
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
                            ).props("outlined dense").classes("w-48").tooltip(
                                "Polling interval in seconds to re-sync remote Source-of-Truth URLs (OpenAPI, WAF, TLS). Set to 0 (default) to disable periodic polling (e.g. 0, 30, 60)."
                            )

                        ui.select(
                            options=COMMON_NGINX_MODULES,
                            label="Dynamic NGINX Modules (.output.nms.modules)",
                            multiple=True,
                            value=form["nms_modules"],
                            new_value_mode="add-unique",
                            on_change=lambda e: (form.update({"nms_modules": list(e.value or [])}), _refresh_preview()),
                        ).props("outlined dense use-chips").classes("w-full").tooltip(
                            "Dynamic modules loaded in nginx.conf via load_module (e.g. ngx_http_js_module for body validation, ngx_http_app_protect_module for F5 WAF)."
                        )
                else:
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        ui.label("NGINX One Console Settings (.output.nginxone)").classes("text-xs font-bold uppercase tracking-wider text-sky-500")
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
                            ).props("outlined dense").classes("w-48").tooltip(
                                "Polling interval in seconds to re-sync remote Source-of-Truth URLs (OpenAPI, WAF, TLS). Set to 0 (default) to disable periodic polling (e.g. 0, 30, 60)."
                            )

                        ui.select(
                            options=COMMON_NGINX_MODULES,
                            label="Dynamic NGINX Modules (.output.nginxone.modules)",
                            multiple=True,
                            value=form["n1_modules"],
                            new_value_mode="add-unique",
                            on_change=lambda e: (form.update({"n1_modules": list(e.value or [])}), _refresh_preview()),
                        ).props("outlined dense use-chips").classes("w-full").tooltip(
                            "Dynamic modules loaded in nginx.conf via load_module (e.g. ngx_http_js_module, ngx_http_oidc_module)."
                        )

                # NGINX Plus Subscription Licensing (.output.license)
                with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                    def _toggle_license(e: Any) -> None:
                        form["license_enabled"] = bool(e.value)
                        _rebuild_form_area()
                        _refresh_preview()

                    ui.switch(
                        "Configure NGINX Plus Subscription Reporting (.output.license)",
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
                                "Verify TLS (ssl_verify)",
                                value=form["license_ssl_verify"],
                                on_change=lambda e: (
                                    form.update({"license_ssl_verify": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip(
                                "Validate the TLS server certificate of the usage reporting endpoint (recommended: enabled)."
                            )
                            ui.checkbox(
                                "180-Day Grace Period (grace_period)",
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
    _rebuild_form_area()
    _refresh_preview()
