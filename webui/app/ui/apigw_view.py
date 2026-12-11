"""API Gateway Use Case SPA builder with OpenAPI v2.0–v3.2 import, validation, and Redis profile attachment."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import events, ui

from app.builder import build_api_gateway_declaration
from app.openapi_validator import validate_openapi_source
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    cm_theme,
    confirm_delete_dialog,
    copy_to_clipboard,
    format_ui_error,
    nd_badge,
    page_title_bar,
    select_opts_with_value,
)

SAMPLE_PETSTORE_OAS31 = """openapi: 3.1.0
info:
  title: Petstore Inventory API
  version: 1.2.0
  description: Sample OpenAPI 3.1 contract demonstrating v5.7 body, parameter, method, and status enforcement.
servers:
  - url: https://inventory.internal.example.com:8443/api
paths:
  /pets:
    get:
      summary: List pets
      parameters:
        - name: status
          in: query
          required: true
          schema:
            type: string
            enum: [available, pending, sold]
      responses:
        '200':
          description: Pet catalog array
    post:
      summary: Register a new pet
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [name, species]
              additionalProperties: false
              properties:
                name:
                  type: string
                  minLength: 2
                species:
                  type: string
                  enum: [dog, cat, bird]
                age:
                  type: integer
                  minimum: 0
      responses:
        '201':
          description: Created
        '400':
          description: Validation error
  /pets/{petId}:
    get:
      summary: Retrieve pet by ID
      parameters:
        - name: petId
          in: path
          required: true
          schema:
            type: string
      responses:
        '200':
          description: Pet details
        '404':
          description: Not found
    delete:
      summary: Remove pet record
      parameters:
        - name: X-Confirm-Delete
          in: header
          required: true
          schema:
            type: string
      responses:
        '204':
          description: Deleted
"""


def default_apigw_state() -> dict[str, Any]:
    return {
        "deployment_id": "",
        "deployment_name": "Petstore API Gateway",
        "deployment_description": "OpenAPI 3.1 contract-enforced API Gateway on /v1",
        "server_name": "petstore_apigw",
        "server_names": "api.example.com",
        "base_uri": "/v1",
        "urimatch": "prefix",
        "resolver_profile": "",
        "set_http_resolver": True,
        "listen": {
            "address": "80",
            "http2": False,
            "tls_enabled": False,
            "certificate": "",
            "key": "",
            "acme_issuer": "",
            "ciphers": "",
            "protocols": ["TLSv1.2", "TLSv1.3"],
            "mtls_profile": "",
        },
        "openapi_source_type": "inline",
        "openapi_content": SAMPLE_PETSTORE_OAS31,
        "fetch_remote": False,
        "openapi_server_auth_profile": "",
        "server_url": "",
        "enforcement": {
            "enabled": True,
            "strip_uri": True,
            "enforce_methods": True,
            "enforce_bodies": True,
            "enforce_parameters": True,
            "enforce_response_codes": True,
        },
        "authentication": {
            "client_profiles": [],
            "enforce_on_paths": False,
            "paths": [],
        },
        "authorization_rules": [],
        "rate_limit_rules": [],
        "cache_rules": [],
        "server_waf": {
            "enabled": False,
            "policy": "",
            "log_enabled": False,
            "log_profile_name": "",
            "log_destination": "syslog:server=127.0.0.1:514",
        },
        "location_waf": {
            "enabled": False,
            "policy": "",
            "log_enabled": False,
            "log_profile_name": "",
            "log_destination": "syslog:server=127.0.0.1:514",
        },
        "developer_portal": {
            "enabled": False,
            "type": "redocly",
            "redocly_uri": "/devportal.html",
            "backstage_name": "petstore-api",
            "backstage_lifecycle": "production",
            "backstage_owner": "platform-team",
            "backstage_system": "commerce",
            "readme_api_key": "",
            "readme_branch": "v1.0",
            "readme_unique_id": "",
        },
        "visibility": {
            "enabled": False,
            "moesif_application_id": "",
            "moesif_plugin_path": "/usr/local/share/lua/5.1/resty/moesif",
        },
        "server_log": {
            "access_destination": "",
            "access_format": "combined",
            "access_condition": "",
            "error_destination": "",
            "error_level": "info",
        },
    }


def render_apigw_view(
    store: RedisStore,
    initial_deployment: dict[str, Any] | None,
    on_saved: Callable[[str], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
) -> None:
    """Render the complete API Gateway Use Case builder."""
    state = default_apigw_state()
    if initial_deployment and initial_deployment.get("use_case") == "api_gateway":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            for k, v in saved_ui.items():
                state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    spec_report_holder: dict[str, Any] = {"report": None}
    expansion_state: dict[str, bool] = {"devportal": False, "telemetry": False}

    def _run_spec_validation(notify_user: bool = False) -> dict[str, Any]:
        rep = validate_openapi_source(
            source_type=state["openapi_source_type"],
            content=state["openapi_content"],
            fetch_remote=bool(state["fetch_remote"]),
        )
        spec_report_holder["report"] = rep
        if notify_user:
            if rep.get("valid"):
                stats = rep.get("stats") or {}
                ui.notify(
                    f"OpenAPI {rep.get('spec_version')} valid: {stats.get('path_count', 0)} paths, {stats.get('operation_count', 0)} operations",
                    type="positive",
                )
            else:
                ui.notify("OpenAPI validation failed: " + "; ".join(rep.get("errors") or []), type="negative")
        return rep

    _run_spec_validation(notify_user=False)

    save_btn_ref: dict[str, Any] = {"btn": None}

    def _reset_new() -> None:
        state.clear()
        state.update(default_apigw_state())
        expansion_state.update({"devportal": False, "telemetry": False})
        if save_btn_ref["btn"] is not None:
            save_btn_ref["btn"].set_text("Save Deployment to Redis")
        _run_spec_validation(False)
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()

    def _load_saved_deployment(rec: dict[str, Any]) -> None:
        state.clear()
        state.update(default_apigw_state())
        saved_ui = copy.deepcopy(rec.get("ui_state") or {})
        for k, v in saved_ui.items():
            state[k] = v
        state["deployment_id"] = rec["id"]
        state["deployment_name"] = rec.get("name", state["deployment_name"])
        state["deployment_description"] = rec.get("description", "")
        if save_btn_ref["btn"] is not None:
            save_btn_ref["btn"].set_text("Update Deployment")
        _run_spec_validation(False)
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()

    def _delete_saved_deployment(did: str) -> None:
        store.delete_deployment(did)
        if state.get("deployment_id") == did:
            state["deployment_id"] = ""
            if save_btn_ref["btn"] is not None:
                save_btn_ref["btn"].set_text("Save Deployment to Redis")
        ui.notify("API Gateway deployment deleted from Redis.", type="info")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()
        on_data_changed()

    def _save_deployment() -> None:
        if not str(state["deployment_name"]).strip():
            ui.notify("Deployment name is required.", type="negative")
            return
        try:
            compiled = build_api_gateway_declaration(state, store)
            saved = store.save_deployment(
                name=state["deployment_name"],
                use_case="api_gateway",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=state["deployment_id"] or None,
            )
            state["deployment_id"] = saved["id"]
            if save_btn_ref["btn"] is not None:
                save_btn_ref["btn"].set_text("Update Deployment")
            ui.notify(f"API Gateway deployment '{saved['name']}' saved to Redis (ID: {saved['id'][:8]}...)", type="positive")
            _rebuild_saved_list()
            _rebuild_form()
            _refresh_preview()
            on_data_changed()
            on_saved(saved["id"])
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _render_actions() -> None:
        ui.button("New API Gateway", icon="add", on_click=_reset_new).props("outline no-caps dense")
        save_btn_ref["btn"] = (
            ui.button(
                "Update Deployment" if state["deployment_id"] else "Save Deployment to Redis",
                icon="save",
                on_click=_save_deployment,
            )
            .props("unelevated no-caps color=primary dense")
            .classes("px-3")
        )

    page_title_bar(
        title="API Gateway Builder",
        subtitle="Import & validate OpenAPI 2.0–3.2 contracts, configure v5.7 enforcement, and attach Redis security/traffic profiles.",
        icon="hub",
        actions=_render_actions,
    )

    with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
        with ui.column().classes("flex-1 min-w-[420px] gap-4"):
            saved_list_container = ui.column().classes("w-full gap-2")
            form_col = ui.column().classes("w-full gap-4")
        with ui.column().classes("w-[440px] max-xl:w-full shrink-0"):
            preview = LiveJsonPanel(
                title="Live .declaration JSON",
                is_dark_getter=is_dark_getter,
                register_editor=register_editor,
                height_class="h-[560px]",
            )

    def _rebuild_saved_list() -> None:
        saved_list_container.clear()
        with saved_list_container:
            try:
                items = store.list_deployments("api_gateway")
            except Exception as exc:
                ui.label(f"Redis unavailable: {exc}").classes("text-xs text-red-400")
                return

            with ui.card().classes("nd-card w-full p-4 gap-2"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Saved in Redis ({len(items)})").classes("text-sm font-semibold")
                    ui.label("API Gateway deployments persisted for REST declaration & full assembly").classes("text-xs nd-muted")

                if not items:
                    ui.label("No API Gateway deployments stored in Redis yet.").classes("text-xs nd-muted py-2")
                else:
                    for item in items:
                        is_sel = item["id"] == state.get("deployment_id")
                        b_cls = "border-emerald-500/60" if is_sel else ""
                        ui_st = item.get("ui_state") or {}
                        base_uri = ui_st.get("base_uri") or ""
                        badge_txt = f"api_gateway · {base_uri}" if base_uri else "api_gateway"
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3 py-2 gap-2 {b_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click", lambda _, r=item: _load_saved_deployment(r)
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(item["name"]).classes("text-sm font-semibold")
                                    nd_badge(badge_txt, variant="emerald", extra_classes="text-[10px]")
                                desc_part = f" · {item['description']}" if item.get("description") else ""
                                ui.label(f"ID: {item['id'][:12]}...{desc_part}").classes("text-[11px] font-mono nd-muted")

                            with ui.row().classes("items-center gap-1"):
                                ep = f"/api/v1/deployments/{item['id']}/declaration"
                                ui.button(
                                    icon="link",
                                    on_click=lambda _, p=ep: copy_to_clipboard(p, f"Copied {p}"),
                                ).props("flat dense round size=sm").tooltip(f"Copy REST path: {ep}")
                                ui.button(
                                    icon="edit",
                                    on_click=lambda _, r=item: _load_saved_deployment(r),
                                ).props("flat dense round size=sm").tooltip("Load into editor")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, did=item["id"], nm=item["name"]: confirm_delete_dialog(
                                        "API Gateway deployment",
                                        nm,
                                        lambda: _delete_saved_deployment(did),
                                    ),
                                ).props("flat dense round size=sm color=negative").tooltip("Delete from Redis")

    def _refresh_preview() -> None:
        ep = f"/api/v1/deployments/{state['deployment_id']}/declaration" if state["deployment_id"] else ""
        try:
            decl = build_api_gateway_declaration(state, store)
            preview.update_preview(payload=decl, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(
                payload=getattr(exc, "draft_declaration", None),
                error=format_ui_error(exc).removeprefix("Validation error: "),
                endpoint_url=ep,
            )

    async def _handle_spec_upload(e: events.UploadEventArguments) -> None:
        text = await e.file.text()
        state["openapi_source_type"] = "inline"
        state["openapi_content"] = text
        _run_spec_validation(notify_user=True)
        _rebuild_form()
        _refresh_preview()

    def _rebuild_form() -> None:
        form_col.clear()

        # Fetch available reusable profiles from Redis
        try:
            all_auth = store.list_profiles("authentication")
            client_auth_names = [p["name"] for p in all_auth if p.get("subtype") == "client"]
            server_auth_names = [p["name"] for p in all_auth if p.get("subtype") == "server"]
            authz_names = [p["name"] for p in store.list_profiles("authorization")]
            rl_names = [p["name"] for p in store.list_profiles("rate_limit")]
            resolver_names = [p["name"] for p in store.list_profiles("resolvers")]
            all_waf = store.list_profiles("waf")
            waf_policy_names = [p["name"] for p in all_waf if p.get("subtype") == "policy"]
            waf_log_names = [p["name"] for p in all_waf if p.get("subtype") == "log_profile"]
            all_certs = store.list_profiles("certificates")
            cert_names = [p["name"] for p in all_certs if p.get("subtype") == "certificate"]
            key_names = [p["name"] for p in all_certs if p.get("subtype") == "key"]
            cache_names = [p["name"] for p in store.list_profiles("cache")]
        except Exception:
            client_auth_names = server_auth_names = authz_names = rl_names = []
            resolver_names = waf_policy_names = waf_log_names = cert_names = key_names = cache_names = []

        rep = spec_report_holder.get("report") or _run_spec_validation(False)
        discovered_paths: list[str] = rep.get("paths") or []

        with form_col:
            # 1. Deployment Metadata & Virtual Server
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("1. Deployment Metadata & Edge Listener").classes("text-sm font-bold uppercase tracking-wider text-emerald-500")
                    if state["deployment_id"]:
                        nd_badge(f"Deployment ID: {state['deployment_id']}", variant="emerald", extra_classes="font-mono text-xs")

                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Deployment Name *",
                        value=state["deployment_name"],
                        on_change=lambda e: state.update({"deployment_name": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Human-readable deployment title stored in Redis (e.g. Petstore API Gateway, Orders Edge v1)."
                    )
                    ui.input(
                        "Description",
                        value=state["deployment_description"],
                        on_change=lambda e: state.update({"deployment_description": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional summary notes describing this API Gateway deployment (e.g. OAS 3.1 contract-enforced gateway on /v1)."
                    )

                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "NGINX Server Name * (alphanumeric/_/-)",
                        value=state["server_name"],
                        on_change=lambda e: (state.update({"server_name": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("w-56").tooltip(
                        "Internal NGINX server block identifier (.declaration.http.servers[].name; alphanumeric, '-', '_', e.g. petstore_apigw)."
                    )
                    ui.input(
                        "Virtual Host FQDNs (comma-separated)",
                        placeholder="api.example.com, gw.example.com",
                        value=(
                            ", ".join(state["server_names"])
                            if isinstance(state["server_names"], list)
                            else state["server_names"]
                        ),
                        on_change=lambda e: (state.update({"server_names": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Comma-separated HTTP Host header FQDNs matched by NGINX server_name (e.g. api.example.com, gw.example.com)."
                    )
                    ui.input(
                        "Gateway Base URI *",
                        placeholder="/v1",
                        value=state["base_uri"],
                        on_change=lambda e: (state.update({"base_uri": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("w-36").tooltip(
                        "Base URL path prefix mounting this API Gateway on NGINX (e.g. /v1, /api, or /)."
                    )

                res_opts = {"": "(None)"} | {r: r for r in resolver_names}
                with ui.row().classes("w-full gap-3 items-center"):
                    ui.input(
                        "Listen Address / Port",
                        placeholder="80 or 0.0.0.0:8443",
                        value=state["listen"]["address"],
                        on_change=lambda e: (state["listen"].update({"address": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("w-48").tooltip(
                        "Socket port or IP:port where NGINX listens for incoming API traffic (e.g. 80, 443, 0.0.0.0:8443)."
                    )
                    ui.select(
                        options=res_opts,
                        label="DNS Resolver Profile (from Redis)",
                        value=state["resolver_profile"] if state["resolver_profile"] in res_opts else "",
                        on_change=lambda e: (state.update({"resolver_profile": e.value or ""}), _refresh_preview()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional DNS Resolver profile from Redis used to resolve dynamic upstream or JWKS/OIDC FQDNs (e.g. coredns_internal)."
                    )
                    ui.checkbox(
                        "HTTP/2",
                        value=state["listen"]["http2"],
                        on_change=lambda e: (state["listen"].update({"http2": bool(e.value)}), _refresh_preview()),
                    ).tooltip("Enable HTTP/2 multiplexing on this listener (`http2 on;`).")
                    ui.switch(
                        "TLS / HTTPS",
                        value=state["listen"]["tls_enabled"],
                        on_change=lambda e: (
                            state["listen"].update({"tls_enabled": bool(e.value)}),
                            _rebuild_form(),
                            _refresh_preview(),
                        ),
                    ).tooltip("Enable HTTPS TLS termination on this listener using a TLS Certificate & Private Key from Redis.")

                if state["listen"]["tls_enabled"]:
                    mtls_opts = {"": "(None)"} | {c: c for c in client_auth_names}
                    ac_opts, ac_val = select_opts_with_value(cert_names, state["listen"]["certificate"])
                    ak_opts, ak_val = select_opts_with_value(key_names, state["listen"]["key"])
                    with ui.row().classes("w-full nd-subcard p-3 gap-3 items-center"):
                        ui.select(
                            options=ac_opts,
                            label="TLS Certificate Name *",
                            value=ac_val,
                            new_value_mode="add-unique",
                            on_change=lambda e: (
                                state["listen"].update({"certificate": e.value or ""}),
                                _refresh_preview(),
                            ),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "Select or type the TLS Certificate profile name configured under Profiles -> TLS (e.g. edge_tls_cert)."
                        )
                        ui.select(
                            options=ak_opts,
                            label="TLS Private Key Name *",
                            value=ak_val,
                            new_value_mode="add-unique",
                            on_change=lambda e: (
                                state["listen"].update({"key": e.value or ""}),
                                _refresh_preview(),
                            ),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "Select or type the matching TLS Private Key profile name configured under Profiles -> TLS (e.g. edge_tls_key)."
                        )
                        ui.select(
                            options=mtls_opts,
                            label="Listener Client mTLS Profile",
                            value=state["listen"]["mtls_profile"] if state["listen"]["mtls_profile"] in mtls_opts else "",
                            on_change=lambda e: (
                                state["listen"].update({"mtls_profile": e.value or ""}),
                                _refresh_preview(),
                            ),
                        ).props("outlined dense").classes("w-56").tooltip(
                            "Optional Client mTLS Authentication profile enforcing client certificate verification at TLS handshake."
                        )

            # 2. OpenAPI Schema Import & Validation
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("2. OpenAPI / Swagger Specification (OAS 2.0, 3.0.x, 3.1.x, 3.2.x)").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    with ui.row().classes("items-center gap-2"):
                        ui.button(
                            "Load Sample OAS 3.1",
                            icon="auto_fix_high",
                            on_click=lambda: (
                                state.update({"openapi_source_type": "inline", "openapi_content": SAMPLE_PETSTORE_OAS31}),
                                _run_spec_validation(True),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")
                        ui.button(
                            "Validate & Inspect Spec",
                            icon="fact_check",
                            on_click=lambda: (_run_spec_validation(True), _rebuild_form(), _refresh_preview()),
                        ).props("unelevated dense no-caps size=sm color=primary")

                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    ui.toggle(
                        {
                            "inline": "Inline YAML / JSON / File Upload",
                            "url": "Remote GitOps HTTP(S) URL",
                        },
                        value=state["openapi_source_type"],
                        on_change=lambda e: (
                            state.update(
                                {
                                    "openapi_source_type": e.value,
                                    "openapi_content": (
                                        "https://petstore3.swagger.io/api/v3/openapi.json"
                                        if e.value == "url" and not state["openapi_content"].startswith("http")
                                        else (
                                            SAMPLE_PETSTORE_OAS31
                                            if e.value == "inline" and state["openapi_content"].startswith("http")
                                            else state["openapi_content"]
                                        )
                                    ),
                                }
                            ),
                            _run_spec_validation(False),
                            _rebuild_form(),
                            _refresh_preview(),
                        ),
                    ).props("no-caps unelevated toggle-color=primary").tooltip(
                        "Provide an OpenAPI 2.0–3.2 YAML/JSON contract inline (or via file upload) or reference a remote GitOps HTTP(S) URL."
                    )

                    sauth_opts = {"": "(None - Public Source)"} | {a: a for a in server_auth_names}
                    ui.select(
                        options=sauth_opts,
                        label="Source-of-Truth Auth Profile (Redis)",
                        value=(
                            state["openapi_server_auth_profile"]
                            if state["openapi_server_auth_profile"] in sauth_opts
                            else ""
                        ),
                        on_change=lambda e: (
                            state.update({"openapi_server_auth_profile": e.value or ""}),
                            _refresh_preview(),
                        ),
                    ).props("outlined dense").classes("w-64").tooltip(
                        "Optional Upstream/SoT authentication profile from Redis used by the Declarative API when fetching protected OpenAPI URLs."
                    )

                if state["openapi_source_type"] == "inline":
                    ui.upload(
                        label="Drop or select OpenAPI .yaml / .json file to import",
                        auto_upload=True,
                        max_files=1,
                        on_upload=_handle_spec_upload,
                    ).props("flat bordered accept=.yaml,.yml,.json").classes("w-full").tooltip(
                        "Upload a local Swagger 2.0 or OpenAPI 3.0 / 3.1 / 3.2 .yaml, .yml, or .json specification file."
                    )

                    with ui.element("div").classes("w-full h-56 nd-code-box").tooltip(
                        "Paste or edit your OpenAPI 2.0 / 3.0.x / 3.1.x / 3.2.x YAML or JSON contract (auto Base64-encoded in the declaration)."
                    ):
                        spec_cm = ui.codemirror(
                            value=state["openapi_content"],
                            language="JSON" if state["openapi_content"].lstrip().startswith("{") else "YAML",
                            theme=cm_theme(is_dark_getter()),
                            on_change=lambda e: state.update({"openapi_content": e.value}),
                        ).classes("w-full h-full text-xs")
                        register_editor(spec_cm)
                else:
                    with ui.row().classes("w-full gap-3 items-center"):
                        ui.input(
                            "Remote OpenAPI Specification URL *",
                            placeholder="https://gitops.example.com/apis/orders-v3.yaml",
                            value=state["openapi_content"],
                            on_change=lambda e: (state.update({"openapi_content": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("flex-1").tooltip(
                            "HTTP(S) URL serving your OpenAPI YAML or JSON contract (e.g. https://gitops.example.com/apis/orders-v3.yaml)."
                        )
                        ui.checkbox(
                            "Live Fetch Remote URL on Validate",
                            value=state["fetch_remote"],
                            on_change=lambda e: state.update({"fetch_remote": bool(e.value)}),
                        ).tooltip(
                            "When checked, clicking 'Validate & Inspect Spec' downloads and parses the remote OpenAPI URL to populate discovered paths."
                        )

                # Contract Inspection Summary Banner
                with ui.column().classes("w-full nd-subcard p-3 gap-2"):
                    if rep.get("valid"):
                        stats = rep.get("stats") or {}
                        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                            with ui.row().classes("items-center gap-2"):
                                ui.icon("check_circle", size="18px").classes("text-emerald-500")
                                ui.label(f"{rep.get('title', 'Valid Spec')}").classes("text-sm font-semibold")
                                nd_badge(f"OAS {rep.get('spec_version')}", variant="emerald", extra_classes="text-[10px]")
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                nd_badge(f"{stats.get('path_count', 0)} Paths", variant="sky", extra_classes="text-[10px]")
                                nd_badge(f"{stats.get('operation_count', 0)} Operations", variant="sky", extra_classes="text-[10px]")
                                nd_badge(
                                    f"{stats.get('body_schema_operations', 0)} Body Schemas (njs)",
                                    variant="amber",
                                    extra_classes="text-[10px]",
                                )
                                nd_badge(
                                    f"{stats.get('enforced_required_params', 0)} Required Params",
                                    variant="amber",
                                    extra_classes="text-[10px]",
                                )

                        if rep.get("servers"):
                            srv_urls = ", ".join(s["url"] for s in rep["servers"])
                            ui.label(f"Resolved Spec Servers: {srv_urls}").classes("text-xs font-mono nd-muted")

                        for w in rep.get("warnings") or []:
                            ui.label(f"Note: {w}").classes("text-xs text-amber-500")

                        if rep.get("endpoints"):
                            with ui.expansion(
                                f"Inspect Discovered Endpoints ({len(rep['endpoints'])})",
                                icon="route",
                            ).classes("w-full text-xs"):
                                for ep_item in rep["endpoints"]:
                                    with ui.row().classes("w-full items-center justify-between py-1 border-b border-slate-500/10"):
                                        ui.label(ep_item["path"]).classes("font-mono text-xs font-medium")
                                        with ui.row().classes("gap-1"):
                                            for m in ep_item["methods"]:
                                                lbl = f"{m['method']}{' [body]' if m['has_body_schema'] else ''}"
                                                nd_badge(
                                                    lbl,
                                                    variant="emerald" if m["has_body_schema"] else "neutral",
                                                    extra_classes="text-[10px] font-mono",
                                                )
                    else:
                        for err in rep.get("errors") or ["Invalid OpenAPI specification"]:
                            ui.label(f"Validation Error: {err}").classes("text-xs text-red-400 font-medium")

            # 3. v5.7 Contract Enforcement Matrix
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                ui.label("3. API Gateway Routing & v5.7 Contract Enforcement").classes(
                    "text-sm font-bold uppercase tracking-wider text-emerald-500"
                )
                enf = state["enforcement"]
                with ui.row().classes("w-full gap-3 items-center"):
                    ui.input(
                        "Fallback / Override Upstream Destination URL (api_gateway.server_url)",
                        placeholder="https://backend.internal.example.com:8443",
                        value=state["server_url"],
                        on_change=lambda e: (state.update({"server_url": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional backend base URL overriding or supplying the OpenAPI 'servers' block (e.g. https://inventory.internal.example.com:8443)."
                    )
                    ui.switch(
                        "Strip Location Base URI (strip_uri)",
                        value=enf["strip_uri"],
                        on_change=lambda e: (enf.update({"strip_uri": bool(e.value)}), _refresh_preview()),
                    ).tooltip(
                        "When enabled, strips the Gateway Base URI prefix (e.g. /v1) before forwarding requests to the upstream server."
                    )

                with ui.element("div").classes("grid grid-cols-2 max-md:grid-cols-1 gap-3 w-full"):
                    _enforcement_tile(
                        title="Enforce HTTP Methods (enforce_methods)",
                        desc="Restricts each OpenAPI endpoint strictly to documented HTTP methods via limit_except.",
                        value=enf["enforce_methods"],
                        on_toggle=lambda v: (enf.update({"enforce_methods": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Request Bodies & Schemas (enforce_bodies · v5.7)",
                        desc="Validates required bodies, Content-Type, and JSON/form/text schemas via auto-generated njs.",
                        value=enf["enforce_bodies"],
                        on_toggle=lambda v: (enf.update({"enforce_bodies": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Query & Header Parameters (enforce_parameters)",
                        desc="Rejects requests missing mandatory query/header parameters or violating enum constraints.",
                        value=enf["enforce_parameters"],
                        on_toggle=lambda v: (enf.update({"enforce_parameters": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Upstream Response Codes (enforce_response_codes · v5.7)",
                        desc="Masks undocumented upstream HTTP status codes via proxy_intercept_errors.",
                        value=enf["enforce_response_codes"],
                        on_toggle=lambda v: (enf.update({"enforce_response_codes": v}), _refresh_preview()),
                    )

            # 4. Attach Optional Reusable Profiles from Redis
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                ui.label("4. Attach Reusable Security & Traffic Profiles (from Redis)").classes(
                    "text-sm font-bold uppercase tracking-wider text-emerald-500"
                )

                # 4a. Client Authentication
                with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                    ui.label("Per-URI Client Authentication").classes("text-xs font-bold uppercase nd-muted")
                    with ui.row().classes("w-full gap-3 items-center"):
                        ui.select(
                            options=client_auth_names,
                            label="Client Authentication Profiles (JWT / OIDC / mTLS)",
                            multiple=True,
                            value=[p for p in state["authentication"]["client_profiles"] if p in client_auth_names],
                            on_change=lambda e: (
                                state["authentication"].update({"client_profiles": list(e.value or [])}),
                                _refresh_preview(),
                            ),
                        ).props("outlined dense use-chips").classes("flex-1").tooltip(
                            "Select one or more Client Authentication profiles from Redis (JWT, OIDC, or mTLS) to enforce on API endpoints."
                        )
                        ui.switch(
                            "Enforce Only on Selected Paths",
                            value=state["authentication"]["enforce_on_paths"],
                            on_change=lambda e: (
                                state["authentication"].update({"enforce_on_paths": bool(e.value)}),
                                _refresh_preview(),
                            ),
                        ).tooltip("True: enforce only on listed paths · False: enforce on ALL paths except listed paths")
                    ui.select(
                        options=discovered_paths,
                        label="Scoped OpenAPI Paths (authentication.paths)",
                        multiple=True,
                        new_value_mode="add-unique",
                        value=state["authentication"]["paths"],
                        on_change=lambda e: (
                            state["authentication"].update({"paths": list(e.value or [])}),
                            _refresh_preview(),
                        ),
                    ).props("outlined dense use-chips").classes("w-full").tooltip(
                        "OpenAPI relative paths included or excluded from authentication depending on the switch above (e.g. /pets, /pets/{petId})."
                    )

                # 4b. Authorization Rules
                with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("Per-URI JWT Claims Authorization").classes("text-xs font-bold uppercase nd-muted")
                        ui.button(
                            "Attach Authorization Profile",
                            icon="add",
                            on_click=lambda: (
                                state["authorization_rules"].append(
                                    {
                                        "profile": authz_names[0] if authz_names else "",
                                        "enforce_on_paths": True,
                                        "paths": [],
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")
                    for idx, az_rule in enumerate(state["authorization_rules"]):
                        with ui.row().classes("w-full items-center gap-2"):
                            ui.select(
                                options=authz_names,
                                label="Authorization Profile",
                                value=az_rule["profile"] if az_rule["profile"] in authz_names else None,
                                on_change=lambda e, r=az_rule: (r.update({"profile": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-52").tooltip(
                                "JWT Claims Authorization profile from Redis enforcing RBAC claims (e.g. jwt_admin_rbac)."
                            )
                            ui.select(
                                options=discovered_paths,
                                label="Target / Excluded Paths",
                                multiple=True,
                                new_value_mode="add-unique",
                                value=az_rule["paths"],
                                on_change=lambda e, r=az_rule: (r.update({"paths": list(e.value or [])}), _refresh_preview()),
                            ).props("outlined dense use-chips").classes("flex-1").tooltip(
                                "OpenAPI paths where this RBAC rule is applied or bypassed (e.g. /pets/{petId})."
                            )
                            ui.checkbox(
                                "Only Listed",
                                value=az_rule["enforce_on_paths"],
                                on_change=lambda e, r=az_rule: (
                                    r.update({"enforce_on_paths": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip("Checked: enforce RBAC only on listed paths. Unchecked: enforce on all paths except listed.")
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, i=idx: (
                                    state["authorization_rules"].pop(i),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).props("flat dense round color=negative")

                # 4c. Rate Limiting Rules
                with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("Per-URI Rate Limiting").classes("text-xs font-bold uppercase nd-muted")
                        ui.button(
                            "Attach Rate Limit Profile",
                            icon="add",
                            on_click=lambda: (
                                state["rate_limit_rules"].append(
                                    {
                                        "profile": rl_names[0] if rl_names else "",
                                        "httpcode": 429,
                                        "burst": 20,
                                        "delay": 0,
                                        "enforce_on_paths": False,
                                        "paths": [],
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")
                    for idx, rl_rule in enumerate(state["rate_limit_rules"]):
                        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                            ui.select(
                                options=rl_names,
                                label="Rate Limit Profile",
                                value=rl_rule["profile"] if rl_rule["profile"] in rl_names else None,
                                on_change=lambda e, r=rl_rule: (r.update({"profile": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-48").tooltip(
                                "Rate Limit zone profile from Redis defining key variable, memory size, and rate (e.g. per_client_100rps)."
                            )
                            ui.number(
                                "HTTP Code",
                                value=rl_rule["httpcode"],
                                on_change=lambda e, r=rl_rule: (
                                    r.update({"httpcode": int(e.value or 429)}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-24").tooltip(
                                "HTTP status code returned when clients exceed the permitted request rate (typically 429 Too Many Requests or 503)."
                            )
                            ui.number(
                                "Burst",
                                min=0,
                                value=rl_rule["burst"],
                                on_change=lambda e, r=rl_rule: (
                                    r.update({"burst": int(e.value or 0)}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-24").tooltip(
                                "Maximum burst queue size above the steady-state rate before rejecting requests (e.g. 20; 0 disables burst)."
                            )
                            ui.select(
                                options=discovered_paths,
                                label="Paths",
                                multiple=True,
                                new_value_mode="add-unique",
                                value=rl_rule["paths"],
                                on_change=lambda e, r=rl_rule: (r.update({"paths": list(e.value or [])}), _refresh_preview()),
                            ).props("outlined dense use-chips").classes("flex-1 min-w-[160px]").tooltip(
                                "OpenAPI paths targeted or excluded by this rate limit rule (e.g. /pets)."
                            )
                            ui.checkbox(
                                "Only Listed",
                                value=rl_rule["enforce_on_paths"],
                                on_change=lambda e, r=rl_rule: (
                                    r.update({"enforce_on_paths": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip("Checked: rate-limit only listed paths. Unchecked: rate-limit all gateway paths except listed.")
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, i=idx: (
                                    state["rate_limit_rules"].pop(i),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).props("flat dense round color=negative")

                # 4d. F5 WAF for NGINX Policy Attachment
                with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                    ui.label("F5 WAF for NGINX Protection (Location Scope)").classes("text-xs font-bold uppercase nd-muted")
                    lwaf = state["location_waf"]
                    with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                        ui.switch(
                            "Enable F5 WAF Policy",
                            value=lwaf["enabled"],
                            on_change=lambda e: (
                                lwaf.update({"enabled": bool(e.value)}),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).tooltip("Enable F5 App Protect WAF inspection (`app_protect_enable on;`) on this API Gateway location.")
                        if lwaf["enabled"]:
                            ui.select(
                                options=waf_policy_names,
                                label="WAF Policy (from Redis) *",
                                value=lwaf["policy"] if lwaf["policy"] in waf_policy_names else None,
                                on_change=lambda e: (lwaf.update({"policy": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Select a reusable F5 WAF Policy stored in Redis (e.g. strict_api_waf)."
                            )
                            ui.checkbox(
                                "Security Log",
                                value=lwaf["log_enabled"],
                                on_change=lambda e: (
                                    lwaf.update({"log_enabled": bool(e.value)}),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).tooltip("Enable streaming WAF security events to a syslog server, file, or stderr.")
                    if lwaf["enabled"] and lwaf["log_enabled"]:
                        with ui.row().classes("w-full gap-3"):
                            ui.select(
                                options={"" : "(Default)"} | {n: n for n in waf_log_names},
                                label="v5.7 WAF Log Profile",
                                value=lwaf["log_profile_name"] if lwaf["log_profile_name"] in waf_log_names else "",
                                on_change=lambda e: (
                                    lwaf.update({"log_profile_name": e.value or ""}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-56").tooltip(
                                "Select a v5.7 WAF Log Profile from Redis or leave Default (e.g. sec_log_all)."
                            )
                            ui.input(
                                "Syslog / File Destination",
                                value=lwaf["log_destination"],
                                on_change=lambda e: (lwaf.update({"log_destination": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "NGINX App Protect log destination target (e.g. syslog:server=127.0.0.1:514, /var/log/app_protect/security.log, or stderr)."
                            )

                # 4e. Developer Portal (starts closed; stays open when enabled / portal type changed)
                with ui.expansion(
                    "Developer Portal",
                    icon="language",
                    value=expansion_state["devportal"],
                    on_value_change=lambda e: expansion_state.update({"devportal": bool(e.value)}),
                ).classes("w-full nd-subcard px-2"):
                    devportal_inner = ui.column().classes("w-full p-2 gap-3")

                    def _render_devportal_inner() -> None:
                        devportal_inner.clear()
                        dp = state["developer_portal"]
                        with devportal_inner:
                            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                                ui.switch(
                                    "Publish Developer Portal",
                                    value=dp["enabled"],
                                    on_change=lambda e: (
                                        dp.update({"enabled": bool(e.value)}),
                                        expansion_state.update({"devportal": True}),
                                        _render_devportal_inner(),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Automatically publish interactive OpenAPI documentation alongside this API Gateway.")
                                if dp["enabled"]:
                                    ui.select(
                                        options={
                                            "redocly": "Redocly (Hosted by NGINX)",
                                            "backstage": "Backstage.io Manifest",
                                            "readme": "ReadMe.com (v5.7)",
                                        },
                                        label="Portal Type",
                                        value=dp["type"],
                                        on_change=lambda e: (
                                            dp.update({"type": e.value}),
                                            expansion_state.update({"devportal": True}),
                                            _render_devportal_inner(),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-64").tooltip(
                                        "Choose NGINX-served Redocly HTML, Backstage catalog-info.yaml endpoint, or ReadMe.com v5.7 spec sync."
                                    )
                            if dp["enabled"]:
                                if dp["type"] == "redocly":
                                    ui.input(
                                        "Redocly Portal URI",
                                        value=dp["redocly_uri"],
                                        on_change=lambda e: (dp.update({"redocly_uri": e.value}), _refresh_preview()),
                                    ).props("outlined dense").classes("w-full").tooltip(
                                        "URI path on this NGINX virtual server serving rendered Redocly API documentation (e.g. /devportal.html)."
                                    )
                                elif dp["type"] == "backstage":
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.input(
                                            "Component Name *",
                                            value=dp["backstage_name"],
                                            on_change=lambda e: (dp.update({"backstage_name": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "Backstage API entity metadata.name identifier (e.g. petstore-api)."
                                        )
                                        ui.input(
                                            "Owner *",
                                            value=dp["backstage_owner"],
                                            on_change=lambda e: (dp.update({"backstage_owner": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "Backstage spec.owner team or group responsible for this API (e.g. platform-team)."
                                        )
                                        ui.select(
                                            options=["production", "experimental", "deprecated"],
                                            label="Lifecycle",
                                            value=dp["backstage_lifecycle"],
                                            on_change=lambda e: (dp.update({"backstage_lifecycle": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-40").tooltip(
                                            "Backstage spec.lifecycle stage ('production', 'experimental', or 'deprecated')."
                                        )
                                elif dp["type"] == "readme":
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.input(
                                            "ReadMe API Key *",
                                            password=True,
                                            value=dp["readme_api_key"],
                                            on_change=lambda e: (dp.update({"readme_api_key": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "ReadMe.com project API key starting with 'rdme_' used to publish the OpenAPI definition."
                                        )
                                        ui.input(
                                            "Unique Spec ID *",
                                            value=dp["readme_unique_id"],
                                            on_change=lambda e: (dp.update({"readme_unique_id": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "ReadMe.com API definition identifier or x-readme-id (e.g. 64f1a2b3c4d5e6f7a8b9c0d1)."
                                        )
                                        ui.input(
                                            "Version Branch",
                                            value=dp["readme_branch"],
                                            on_change=lambda e: (dp.update({"readme_branch": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-36").tooltip(
                                            "Target ReadMe documentation version branch (e.g. v1.0, stable)."
                                        )

                    _render_devportal_inner()

                # 4f. API Visibility (Moesif) & Optional Response Caching
                with ui.expansion(
                    "API Visibility (Moesif) & Response Caching",
                    icon="tune",
                    value=expansion_state["telemetry"],
                    on_value_change=lambda e: expansion_state.update({"telemetry": bool(e.value)}),
                ).classes("w-full nd-subcard px-2"):
                    telemetry_inner = ui.column().classes("w-full p-2 gap-3")

                    def _render_telemetry_inner() -> None:
                        telemetry_inner.clear()
                        with telemetry_inner:
                            with ui.row().classes("w-full items-center justify-between"):
                                ui.label("Per-URI Response Caching").classes("text-xs font-semibold")
                                if cache_names:
                                    ui.button(
                                        "Add Cache Rule",
                                        icon="add",
                                        on_click=lambda: (
                                            state["cache_rules"].append(
                                                {"profile": cache_names[0], "key": "$scheme$proxy_host$request_uri", "enforce_on_paths": True, "paths": []}
                                            ),
                                            expansion_state.update({"telemetry": True}),
                                            _render_telemetry_inner(),
                                            _refresh_preview(),
                                        ),
                                    ).props("outline dense no-caps size=xs")
                                else:
                                    ui.label("Create a Cache Profile under Profiles → Cache Profiles to attach per-URI caching").classes(
                                        "text-[11px] nd-muted"
                                    )
                            if cache_names:
                                for idx, cr in enumerate(state["cache_rules"]):
                                    with ui.row().classes("w-full items-center gap-2"):
                                        ui.select(
                                            options=cache_names,
                                            label="Cache Profile",
                                            value=cr["profile"] if cr["profile"] in cache_names else None,
                                            on_change=lambda e, r=cr: (r.update({"profile": e.value or ""}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-48").tooltip(
                                            "Select a Cache Profile configured under Profiles -> Cache Profiles (e.g. edge_response_cache)."
                                        )
                                        ui.select(
                                            options=discovered_paths,
                                            label="Cached Paths",
                                            multiple=True,
                                            new_value_mode="add-unique",
                                            value=cr["paths"],
                                            on_change=lambda e, r=cr: (r.update({"paths": list(e.value or [])}), _refresh_preview()),
                                        ).props("outlined dense use-chips").classes("flex-1").tooltip(
                                            "OpenAPI GET endpoints whose upstream responses should be cached in NGINX (e.g. /pets)."
                                        )
                                        ui.button(
                                            icon="delete_outline",
                                            on_click=lambda _, i=idx: (
                                                state["cache_rules"].pop(i),
                                                expansion_state.update({"telemetry": True}),
                                                _render_telemetry_inner(),
                                                _refresh_preview(),
                                            ),
                                        ).props("flat dense round color=negative")

                            vis = state["visibility"]
                            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                                ui.switch(
                                    "Enable Moesif API Telemetry",
                                    value=vis["enabled"],
                                    on_change=lambda e: (
                                        vis.update({"enabled": bool(e.value)}),
                                        expansion_state.update({"telemetry": True}),
                                        _render_telemetry_inner(),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Stream API request/response analytics and monetization telemetry to Moesif.")
                                if vis["enabled"]:
                                    ui.input(
                                        "Moesif Collector Application ID *",
                                        value=vis["moesif_application_id"],
                                        on_change=lambda e: (vis.update({"moesif_application_id": e.value}), _refresh_preview()),
                                    ).props("outlined dense").classes("flex-1").tooltip(
                                        "Moesif Collector Application ID token from your Moesif dashboard (e.g. eyJhcHAiOiI...)."
                                    )

                    _render_telemetry_inner()

    _rebuild_saved_list()
    _rebuild_form()
    _refresh_preview()


def _enforcement_tile(title: str, desc: str, value: bool, on_toggle: Callable[[bool], None]) -> None:
    with ui.row().classes("nd-subcard p-3 items-start justify-between gap-2 no-wrap").tooltip(desc):
        with ui.column().classes("gap-0.5"):
            ui.label(title).classes("text-xs font-semibold")
            ui.label(desc).classes("text-[11px] nd-muted leading-snug")
        ui.switch(value=value, on_change=lambda e: on_toggle(bool(e.value))).props("dense color=primary").tooltip(desc)
