"""API Gateway Use Case SPA builder with OpenAPI v2.0–v3.2 import, validation, and Redis profile attachment."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import events, ui

from app.builder import build_api_gateway_declaration
from app.github_sync import resync_entity_from_github
from app.openapi_validator import validate_openapi_source
from app.store import RedisStore, normalize_deployment_ui_state_to_uuids
from app.ui.deployment_graph import render_deployment_graph_workspace
from app.ui.theme import (
    LiveJsonPanel,
    build_uuid_multiselect_options,
    build_uuid_select_options,
    cm_theme,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_njs_hooks_editor,
    render_saved_redis_sidebar,
    render_tls_listener_fields,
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
        "deployment_name": "",
        "deployment_description": "",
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
            "attached": False,
            "client_profiles": [],
            "enforce_on_paths": True,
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
        "server_log_profile": "",
        "apigw_log_profile": "",
        "http_njs": [],
        "server_njs": [],
        "location_njs": [],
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
    saved_container: Any | None = None,
) -> None:
    """Render the complete API Gateway Use Case builder."""
    state = default_apigw_state()
    if initial_deployment and initial_deployment.get("use_case") == "api_gateway":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
            for k, v in saved_ui.items():
                state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    spec_report_holder: dict[str, Any] = {"report": None}
    expansion_state: dict[str, bool] = {"devportal": False, "telemetry": False, "njs": False}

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

    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    has_initial = bool(initial_deployment and initial_deployment.get("use_case") == "api_gateway")
    view_mode: dict[str, Any] = {"open": has_initial, "graph": False}
    graph_state: dict[str, Any] = {"selected_node": None, "direction": "lr"}
    graph_ctrl: dict[str, Any] = {"refresh_graph": None, "refresh_inspector": None}
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {
        "mounted": False,
        "mode": "builder",
        "form_col": None,
        "preview": None,
        "actions_row": None,
    }

    def _rebuild_actions() -> None:
        row = shell_refs.get("actions_row")
        if row is None:
            return
        row.clear()
        with row:
            if state.get("deployment_id") and not view_mode.get("graph"):
                ui.button(
                    "Layout Graph",
                    icon="account_tree",
                    on_click=lambda: _switch_to_graph_mode(),
                ).props("outline no-caps dense color=secondary").tooltip(
                    "Open interactive Mermaid-style Deployment Layout Graph"
                )
            if state.get("deployment_id"):
                ui.button(
                    "Save as Copy",
                    icon="content_copy",
                    on_click=lambda: _save_deployment(as_copy=True),
                ).props("outline no-caps dense")
            ui.button(
                "Update Deployment" if state.get("deployment_id") else "Save Deployment to Redis",
                icon="save",
                on_click=lambda: _save_deployment(as_copy=False),
            ).props("unelevated no-caps color=primary dense").classes("px-3")

    def _render_actions() -> None:
        shell_refs["actions_row"] = ui.row().classes("items-center gap-2")
        _rebuild_actions()

    def _render_embedded_deployment_editor(host_col: Any) -> None:
        with host_col:
            with ui.card().classes("nd-card w-full px-5 py-3"):
                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-2"):
                        ui.icon("hub", size="18px").classes("text-emerald-500")
                        ui.label(f"Edit API Gateway Deployment: {state.get('deployment_name') or 'Untitled'}").classes(
                            "text-sm font-bold"
                        )
                    _render_actions()
            with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                with ui.column().classes("flex-1 min-w-[340px] gap-4"):
                    shell_refs["form_col"] = ui.column().classes("w-full gap-4")
                with ui.column().classes("w-[380px] 2xl:w-[440px] max-xl:w-full shrink-0"):
                    shell_refs["preview"] = LiveJsonPanel(
                        title="Live Declaration JSON",
                        is_dark_getter=is_dark_getter,
                        register_editor=register_editor,
                        height_class="h-[560px]",
                    )
        _rebuild_form()
        _refresh_preview()

    def _mount_graph_pane() -> None:
        shell_refs.update({"mounted": True, "mode": "graph", "form_col": None, "preview": None, "actions_row": None})
        cur_rec = store.get_deployment(state["deployment_id"]) if state.get("deployment_id") else None
        ctrls = render_deployment_graph_workspace(
            container=right_pane,
            use_case="api_gateway",
            deployment_name=str(state.get("deployment_name") or ""),
            deployment_record=cur_rec,
            ui_state=state,
            store=store,
            graph_state=graph_state,
            on_switch_to_builder=lambda: (
                view_mode.update({"open": True, "graph": False}),
                _rebuild_form(),
                _rebuild_actions(),
                _refresh_preview(),
            ),
            render_deployment_editor_into=_render_embedded_deployment_editor,
            on_data_changed=on_data_changed,
            on_graph_profile_saved=lambda: _rebuild_saved_list(),
            is_dark_getter=is_dark_getter,
            register_editor=register_editor,
        )
        graph_ctrl.update(ctrls)

    def _switch_to_graph_mode() -> None:
        view_mode["open"] = True
        view_mode["graph"] = True
        graph_state["selected_node"] = None
        _rebuild_saved_list()
        _mount_graph_pane()

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update({"mounted": False, "mode": "builder", "form_col": None, "preview": None, "actions_row": None})
            return False
        if view_mode.get("graph"):
            return shell_refs.get("form_col") is not None or shell_refs.get("preview") is not None
        if not shell_refs["mounted"] or shell_refs.get("mode") != "builder":
            right_pane.clear()
            with right_pane:
                page_title_bar(
                    title="API Gateway Builder",
                    subtitle="Import & validate OpenAPI 2.0–3.2 contracts, configure v5.7 enforcement, and attach Redis security/traffic profiles.",
                    icon="hub",
                    actions=_render_actions,
                )
                with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                    with ui.column().classes("flex-1 min-w-[340px] gap-4"):
                        shell_refs["form_col"] = ui.column().classes("w-full gap-4")
                    with ui.column().classes("w-[380px] 2xl:w-[440px] max-xl:w-full shrink-0"):
                        shell_refs["preview"] = LiveJsonPanel(
                            title="Live Declaration JSON",
                            is_dark_getter=is_dark_getter,
                            register_editor=register_editor,
                            height_class="h-[560px]",
                        )
            shell_refs["mounted"] = True
            shell_refs["mode"] = "builder"
        return True

    def _on_add() -> None:
        state.clear()
        state.update(default_apigw_state())
        expansion_state.update({"devportal": False, "telemetry": False})
        view_mode.update({"open": True, "graph": False})
        _run_spec_validation(False)
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _populate_state_from_deployment(fresh: dict[str, Any]) -> None:
        state.clear()
        state.update(default_apigw_state())
        saved_ui = copy.deepcopy(fresh.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
        for k, v in saved_ui.items():
            state[k] = v
        state["deployment_id"] = fresh["id"]
        state["deployment_name"] = fresh.get("name", state["deployment_name"])
        state["deployment_description"] = fresh.get("description", "")

    def _load_saved_deployment(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        _populate_state_from_deployment(fresh)
        view_mode.update({"open": True, "graph": False})
        _run_spec_validation(False)
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _open_saved_deployment_graph(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        _populate_state_from_deployment(fresh)
        view_mode.update({"open": True, "graph": True})
        graph_state["selected_node"] = None
        _run_spec_validation(False)
        _rebuild_saved_list()
        _mount_graph_pane()

    def _clone_saved_deployment(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        state.clear()
        state.update(default_apigw_state())
        saved_ui = copy.deepcopy(fresh.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
        for k, v in saved_ui.items():
            state[k] = v
        existing_names = [it.get("name", "") for it in store.list_deployments("api_gateway")]
        state["deployment_id"] = ""
        state["deployment_name"] = next_clone_name(
            fresh.get("name", state["deployment_name"]),
            existing_names=existing_names,
            counters=get_clone_counters(saved_container),
            counter_key=f"agw:{fresh['id']}",
        )
        state["deployment_description"] = fresh.get("description", "")
        view_mode.update({"open": True, "graph": False})
        _run_spec_validation(False)
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _delete_saved_deployment(did: str) -> None:
        store.delete_deployment(did)
        if state.get("deployment_id") == did:
            state["deployment_id"] = ""
            view_mode.update({"open": False, "graph": False})
            _ensure_right_pane()
        ui.notify("API Gateway deployment deleted from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"] and not view_mode.get("graph"):
            _rebuild_actions()
            _rebuild_form()
            _refresh_preview()
        on_data_changed()

    def _bulk_delete_deployments(dids: list[str]) -> None:
        deleted_set = set(dids)
        for did in dids:
            store.delete_deployment(did)
        if state.get("deployment_id") in deleted_set:
            state["deployment_id"] = ""
            view_mode.update({"open": False, "graph": False})
            _ensure_right_pane()
        ui.notify(f"Deleted {len(dids)} API Gateway deployment(s) from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"] and not view_mode.get("graph"):
            _rebuild_actions()
            _rebuild_form()
            _refresh_preview()
        on_data_changed()

    def _resync_saved_deployment(did: str) -> None:
        try:
            restored = resync_entity_from_github(store, entity_type="deployment", entity_id=did)
            ui.notify(f"Resynced deployment '{restored['name']}' from GitHub.", type="positive")
            if view_mode["open"] and state.get("deployment_id") == did:
                _populate_state_from_deployment(restored)
                _run_spec_validation(False)
                _rebuild_saved_list()
                if view_mode.get("graph"):
                    _mount_graph_pane()
                else:
                    _rebuild_form()
                    _rebuild_actions()
                    _refresh_preview()
            else:
                _rebuild_saved_list()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _save_deployment(as_copy: bool = False) -> None:
        if not str(state["deployment_name"]).strip():
            ui.notify("Deployment name is required.", type="negative")
            return
        try:
            target_id = None if as_copy else (str(state.get("deployment_id") or "").strip() or None)
            target_name = f"{state['deployment_name']} (Copy)" if as_copy else state["deployment_name"]
            is_update = target_id is not None
            compiled = build_api_gateway_declaration(state, store)
            saved = store.save_deployment(
                name=target_name,
                use_case="api_gateway",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=target_id,
            )
            state["deployment_id"] = saved["id"]
            state["deployment_name"] = saved["name"]
            verb = "Updated" if is_update else "Saved"
            ui.notify(f"{verb} API Gateway deployment '{saved['name']}' (ID: {saved['id'][:8]}...)", type="positive")
            _rebuild_saved_list()
            if view_mode.get("graph"):
                _mount_graph_pane()
            else:
                _rebuild_form()
                _rebuild_actions()
                _refresh_preview()
            on_data_changed()
            on_saved(saved["id"])
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _rebuild_saved_list() -> None:
        try:
            items = store.list_deployments("api_gateway")
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="API Gateway Deployments",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new API Gateway Deployment",
            )
            return

        gh_configured = store.has_github_profiles()
        gh_enabled = store.is_github_enabled()
        entries: list[dict[str, Any]] = []
        for item in items:
            gs = item.get("git_sync") if (gh_configured and isinstance(item.get("git_sync"), dict)) else None
            has_remote_baseline = bool(gs and not gs.get("pending_push") and (gs.get("path") or gs.get("baseline")))
            entries.append(
                {
                    "id": item["id"],
                    "title": item["name"],
                    "subtitle": item.get("description") or "",
                    "type_badge": "API GW",
                    "type_variant": "sky",
                    "is_selected": view_mode["open"] and item["id"] == state.get("deployment_id"),
                    "is_git_updated": bool(gs and gs.get("updated")),
                    "is_git_pending_push": bool(gs and gs.get("pending_push")),
                    "git_repo_label": f"{gs.get('repo_full_name', 'GitHub')}@{gs.get('branch', 'main')}" if gs else "",
                    "on_resync": (lambda did=item["id"]: _resync_saved_deployment(did))
                    if (gh_enabled and has_remote_baseline)
                    else None,
                    "on_select": lambda r=item: _load_saved_deployment(r),
                    "on_graph": lambda r=item: _open_saved_deployment_graph(r),
                    "graph_tooltip": "Open deployment layout graph",
                    "on_clone": lambda r=item: _clone_saved_deployment(r),
                    "clone_tooltip": "Clone Deployment",
                    "copy_endpoint": f"/api/v1/deployments/{item['id']}/declaration",
                    "delete_kind_label": "API Gateway deployment",
                    "on_delete": lambda did=item["id"]: _delete_saved_deployment(did),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="API Gateway Deployments — select or click Add",
            entries=entries,
            empty_message="No API Gateway deployments stored in Redis yet. Click Add above to create one.",
            on_add=_on_add,
            add_tooltip="Add a new API Gateway Deployment",
            on_bulk_delete=_bulk_delete_deployments,
        )

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        preview: LiveJsonPanel = shell_refs["preview"]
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
        if not _ensure_right_pane() or shell_refs["form_col"] is None:
            return
        form_col = shell_refs["form_col"]
        form_col.clear()

        # Fetch available reusable profiles from Redis (keyed by UUID)
        try:
            all_auth = store.list_profiles("authentication")
            client_auth_recs = [p for p in all_auth if p.get("subtype") == "client"]
            mtls_auth_recs = [
                p for p in all_auth if p.get("subtype") == "client" and (p.get("data") or {}).get("type") == "mtls"
            ]
            server_auth_recs = [p for p in all_auth if p.get("subtype") == "server"]
            authz_recs = store.list_profiles("authorization")
            rl_recs = store.list_profiles("rate_limit")
            resolver_recs = store.list_profiles("resolvers")
            all_waf = store.list_profiles("waf")
            waf_policy_recs = [p for p in all_waf if p.get("subtype") == "policy"]
            waf_log_recs = [p for p in all_waf if p.get("subtype") == "log_profile"]
            all_certs = store.list_profiles("certificates")
            cert_recs = [p for p in all_certs if p.get("subtype") == "certificate"]
            key_recs = [p for p in all_certs if p.get("subtype") == "key"]
            cache_recs = store.list_profiles("cache")
            http_log_recs = [p for p in store.list_profiles("logging") if p.get("subtype") != "stream"]
            njs_recs = store.list_profiles("njs")
        except Exception:
            client_auth_recs = mtls_auth_recs = server_auth_recs = authz_recs = rl_recs = []
            resolver_recs = waf_policy_recs = waf_log_recs = cert_recs = key_recs = cache_recs = http_log_recs = njs_recs = []

        rep = spec_report_holder.get("report") or _run_spec_validation(False)
        discovered_paths: list[str] = rep.get("paths") or []

        cur_dep_rec = store.get_deployment(state["deployment_id"]) if state.get("deployment_id") else None

        with form_col:
            if cur_dep_rec:
                render_git_origin_banner(
                    cur_dep_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "API Gateway Deployment",
                    cur_dep_rec.get("name", ""),
                    lambda did=cur_dep_rec["id"]: _resync_saved_deployment(did),
                    can_resync=store.is_github_enabled(),
                )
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
                        "Internal NGINX server block identifier (alphanumeric, '-', '_', e.g. petstore_apigw)."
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

                res_opts, res_val = build_uuid_select_options(
                    resolver_recs, state.get("resolver_profile", ""), empty_label="(None)"
                )
                state["resolver_profile"] = res_val or ""
                listener_row = ui.row().classes("w-full gap-3 items-center")
                tls_holder = ui.column().classes("w-full")

                def _render_apigw_tls() -> None:
                    tls_holder.clear()
                    if state["listen"].get("tls_enabled"):
                        with tls_holder:
                            render_tls_listener_fields(
                                listen_dict=state["listen"],
                                cert_names=cert_recs,
                                key_names=key_recs,
                                mtls_names=mtls_auth_recs,
                                on_change=_refresh_preview,
                            )

                with listener_row:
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
                        value=res_val or "",
                        on_change=lambda e: (state.update({"resolver_profile": e.value or ""}), _refresh_preview()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional DNS Resolver profile from Redis used to resolve dynamic upstream or JWKS/OIDC FQDNs (referenced by UUID)."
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
                            _render_apigw_tls(),
                            _refresh_preview(),
                        ),
                    ).tooltip("Enable HTTPS TLS termination on this listener (Certificate, Private Key, TLS Protocols & Ciphers).")

                _render_apigw_tls()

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

                    if state["openapi_source_type"] == "url":
                        sauth_opts, sauth_val = build_uuid_select_options(
                            server_auth_recs,
                            state.get("openapi_server_auth_profile", ""),
                            empty_label="(None - Public Source)",
                        )
                        state["openapi_server_auth_profile"] = sauth_val or ""
                        ui.select(
                            options=sauth_opts,
                            label="Source-of-Truth Auth Profile (Redis)",
                            value=sauth_val or "",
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
                        "Fallback / Override Upstream Destination URL",
                        placeholder="https://backend.internal.example.com:8443",
                        value=state["server_url"],
                        on_change=lambda e: (state.update({"server_url": e.value}), _refresh_preview()),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional backend base URL overriding or supplying the OpenAPI 'servers' block (e.g. https://inventory.internal.example.com:8443)."
                    )
                    ui.switch(
                        "Strip Location Base URI",
                        value=enf["strip_uri"],
                        on_change=lambda e: (enf.update({"strip_uri": bool(e.value)}), _refresh_preview()),
                    ).tooltip(
                        "When enabled, strips the Gateway Base URI prefix (e.g. /v1) before forwarding requests to the upstream server."
                    )

                with ui.element("div").classes("grid grid-cols-2 max-md:grid-cols-1 gap-3 w-full"):
                    _enforcement_tile(
                        title="Enforce HTTP Methods",
                        desc="Restricts each OpenAPI endpoint strictly to documented HTTP methods via limit_except.",
                        value=enf["enforce_methods"],
                        on_toggle=lambda v: (enf.update({"enforce_methods": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Request Bodies & Schemas (v5.7)",
                        desc="Validates required bodies, Content-Type, and JSON/form/text schemas via auto-generated njs.",
                        value=enf["enforce_bodies"],
                        on_toggle=lambda v: (enf.update({"enforce_bodies": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Query & Header Parameters",
                        desc="Rejects requests missing mandatory query/header parameters or violating enum constraints.",
                        value=enf["enforce_parameters"],
                        on_toggle=lambda v: (enf.update({"enforce_parameters": v}), _refresh_preview()),
                    )
                    _enforcement_tile(
                        title="Enforce Upstream Response Codes (v5.7)",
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
                auth_cfg = state["authentication"]
                is_auth_attached = bool(auth_cfg.get("attached") or auth_cfg.get("client_profiles"))
                client_auth_ids = [p["id"] for p in client_auth_recs]

                def _attach_client_auth(ac: dict[str, Any] = auth_cfg) -> None:
                    _, cur_selected = build_uuid_multiselect_options(client_auth_recs, ac.get("client_profiles") or [])
                    if not (ac.get("attached") or cur_selected):
                        ac["attached"] = True
                        ac["enforce_on_paths"] = bool(ac.get("enforce_on_paths", True))
                        ac["paths"] = list(ac.get("paths") or [])
                        ac["client_profiles"] = [client_auth_ids[0]] if client_auth_ids else []
                    else:
                        next_prof = next((pid for pid in client_auth_ids if pid not in cur_selected), None)
                        if next_prof:
                            ac["client_profiles"] = cur_selected + [next_prof]
                    _rebuild_form()
                    _refresh_preview()

                with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("Per-URI Client Authentication").classes("text-xs font-bold uppercase nd-muted")
                        ui.button(
                            "Attach Authentication Profile",
                            icon="add",
                            on_click=_attach_client_auth,
                        ).props("outline dense no-caps size=sm").tooltip(
                            "Attach a Client Authentication profile from Redis (JWT, OIDC, or mTLS) to enforce on API Gateway paths."
                        )
                    if is_auth_attached:
                        ca_opts_map, ca_vals = build_uuid_multiselect_options(
                            client_auth_recs, auth_cfg.get("client_profiles", [])
                        )
                        auth_cfg["client_profiles"] = ca_vals
                        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                            ui.select(
                                options=ca_opts_map,
                                label="Authentication Profile",
                                multiple=True,
                                value=ca_vals,
                                on_change=lambda e: (
                                    auth_cfg.update({"client_profiles": list(e.value or [])}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense use-chips").classes("w-56").tooltip(
                                "Select one or more Client Authentication profiles from Redis (JWT, OIDC, or mTLS) enforced on API endpoints."
                            )
                            ui.select(
                                options=discovered_paths,
                                label="Target / Excluded Paths",
                                multiple=True,
                                new_value_mode="add-unique",
                                value=auth_cfg.get("paths", []),
                                on_change=lambda e: (
                                    auth_cfg.update({"paths": list(e.value or [])}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense use-chips").classes("flex-1 min-w-[160px]").tooltip(
                                "OpenAPI paths where client authentication is enforced or bypassed (e.g. /pets, /pets/{petId})."
                            )
                            ui.checkbox(
                                "Only Listed",
                                value=bool(auth_cfg.get("enforce_on_paths", True)),
                                on_change=lambda e: (
                                    auth_cfg.update({"enforce_on_paths": bool(e.value)}),
                                    _refresh_preview(),
                                ),
                            ).tooltip(
                                "Checked: enforce client authentication only on listed paths. Unchecked: enforce on all gateway paths except listed."
                            )
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda: (
                                    auth_cfg.update(
                                        {
                                            "attached": False,
                                            "client_profiles": [],
                                            "enforce_on_paths": True,
                                            "paths": [],
                                        }
                                    ),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).props("flat dense round color=negative").tooltip(
                                "Remove client authentication attachment"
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
                                        "profile": authz_recs[0]["id"] if authz_recs else "",
                                        "enforce_on_paths": True,
                                        "paths": [],
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm").tooltip(
                            "Attach a JWT Claims Authorization profile from Redis to enforce RBAC on API Gateway paths."
                        )
                    for idx, az_rule in enumerate(state["authorization_rules"]):
                        az_opts_map, az_val = build_uuid_select_options(
                            authz_recs, az_rule.get("profile", ""), empty_label=None
                        )
                        az_rule["profile"] = az_val or ""
                        with ui.row().classes("w-full items-center gap-2"):
                            ui.select(
                                options=az_opts_map,
                                label="Authorization Profile",
                                value=az_val,
                                on_change=lambda e, r=az_rule: (r.update({"profile": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-52").tooltip(
                                "JWT Claims Authorization profile from Redis enforcing RBAC claims (referenced by UUID)."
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
                                        "profile": rl_recs[0]["id"] if rl_recs else "",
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
                        rl_opts_map, rl_val = build_uuid_select_options(
                            rl_recs, rl_rule.get("profile", ""), empty_label=None
                        )
                        rl_rule["profile"] = rl_val or ""
                        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                            ui.select(
                                options=rl_opts_map,
                                label="Rate Limit Profile",
                                value=rl_val,
                                on_change=lambda e, r=rl_rule: (r.update({"profile": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-48").tooltip(
                                "Rate Limit zone profile from Redis defining key variable, memory size, and rate (referenced by UUID)."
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
                            wpol_opts, wpol_val = build_uuid_select_options(
                                waf_policy_recs, lwaf.get("policy", ""), empty_label=None
                            )
                            lwaf["policy"] = wpol_val or ""
                            ui.select(
                                options=wpol_opts,
                                label="WAF Policy (from Redis) *",
                                value=wpol_val,
                                on_change=lambda e: (lwaf.update({"policy": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1").tooltip(
                                "Select a reusable F5 WAF Policy stored in Redis (referenced by UUID)."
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
                        wlog_opts, wlog_val = build_uuid_select_options(
                            waf_log_recs, lwaf.get("log_profile_name", ""), empty_label="(Default)"
                        )
                        lwaf["log_profile_name"] = wlog_val or ""
                        with ui.row().classes("w-full gap-3"):
                            ui.select(
                                options=wlog_opts,
                                label="v5.7 WAF Log Profile",
                                value=wlog_val or "",
                                on_change=lambda e: (
                                    lwaf.update({"log_profile_name": e.value or ""}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-56").tooltip(
                                "Select a v5.7 WAF Log Profile from Redis or leave Default (referenced by UUID)."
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

                # 4f. API Visibility (Moesif), Logging & Optional Response Caching
                with ui.expansion(
                    "API Visibility (Moesif), Logging & Response Caching",
                    icon="tune",
                    value=expansion_state["telemetry"],
                    on_value_change=lambda e: expansion_state.update({"telemetry": bool(e.value)}),
                ).classes("w-full nd-subcard px-2"):
                    telemetry_inner = ui.column().classes("w-full p-2 gap-3")

                    def _render_telemetry_inner() -> None:
                        telemetry_inner.clear()
                        srv_log_opts, srv_log_val = build_uuid_select_options(
                            http_log_recs, state.get("server_log_profile", ""), empty_label="(None)"
                        )
                        state["server_log_profile"] = srv_log_val or ""
                        agw_log_opts, agw_log_val = build_uuid_select_options(
                            http_log_recs, state.get("apigw_log_profile", ""), empty_label="(None)"
                        )
                        state["apigw_log_profile"] = agw_log_val or ""
                        with telemetry_inner:
                            ui.label("Access & Error Log Profiles (from Redis)").classes("text-xs font-semibold")
                            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                                ui.select(
                                    options=srv_log_opts,
                                    label="Server Log Profile (from Redis)",
                                    value=srv_log_val or "",
                                    on_change=lambda e: (
                                        state.update({"server_log_profile": e.value or ""}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                                    "Optional HTTP Log Profile from Redis attached at the virtual server level."
                                )
                                ui.select(
                                    options=agw_log_opts,
                                    label="API Gateway Log Profile (from Redis)",
                                    value=agw_log_val or "",
                                    on_change=lambda e: (
                                        state.update({"apigw_log_profile": e.value or ""}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                                    "Optional HTTP Log Profile from Redis attached to the OpenAPI Gateway location."
                                )
                            with ui.row().classes("w-full items-center justify-between"):
                                ui.label("Per-URI Response Caching").classes("text-xs font-semibold")
                                if cache_recs:
                                    ui.button(
                                        "Add Cache Rule",
                                        icon="add",
                                        on_click=lambda: (
                                            state["cache_rules"].append(
                                                {
                                                    "profile": cache_recs[0]["id"],
                                                    "key": "$scheme$proxy_host$request_uri",
                                                    "enforce_on_paths": True,
                                                    "paths": [],
                                                }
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
                            if cache_recs or state["cache_rules"]:
                                for idx, cr in enumerate(state["cache_rules"]):
                                    ca_opts_map, ca_val = build_uuid_select_options(
                                        cache_recs, cr.get("profile", ""), empty_label=None
                                    )
                                    cr["profile"] = ca_val or ""
                                    with ui.row().classes("w-full items-center gap-2"):
                                        ui.select(
                                            options=ca_opts_map,
                                            label="Cache Profile",
                                            value=ca_val,
                                            on_change=lambda e, r=cr: (r.update({"profile": e.value or ""}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-48").tooltip(
                                            "Select a Cache Profile configured under Profiles -> Cache Profiles (referenced by UUID)."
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

                # 4g. NGINX JavaScript (njs) Custom Hooks
                with ui.expansion(
                    "NGINX JavaScript (njs) Custom Hooks",
                    icon="code",
                    value=expansion_state["njs"],
                    on_value_change=lambda e: expansion_state.update({"njs": bool(e.value)}),
                ).classes("w-full nd-subcard px-2"):
                    with ui.column().classes("w-full p-2 gap-3"):
                        render_njs_hooks_editor(
                            hooks_list=state.setdefault("http_njs", []),
                            scope="http",
                            njs_profile_names=njs_recs,
                            on_change=_refresh_preview,
                            heading="Global HTTP Scope (http.njs — js_set, js_preload_object)",
                            add_label="Add HTTP Hook",
                        )
                        ui.separator()
                        render_njs_hooks_editor(
                            hooks_list=state.setdefault("server_njs", []),
                            scope="server",
                            njs_profile_names=njs_recs,
                            on_change=_refresh_preview,
                            heading="Virtual Server Scope (servers[].njs — js_set, js_preload_object)",
                            add_label="Add Server Hook",
                        )
                        ui.separator()
                        render_njs_hooks_editor(
                            hooks_list=state.setdefault("location_njs", []),
                            scope="location",
                            njs_profile_names=njs_recs,
                            on_change=_refresh_preview,
                            heading="Gateway Location Scope (locations[].njs — all 6 hooks)",
                            add_label="Add Location Hook",
                        )

            with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                if state.get("deployment_id"):
                    ui.button(
                        "Save as Copy",
                        icon="content_copy",
                        on_click=lambda: _save_deployment(as_copy=True),
                    ).props("outline no-caps")
                ui.button(
                    "Update Deployment" if state.get("deployment_id") else "Save Deployment to Redis",
                    icon="save",
                    on_click=lambda: _save_deployment(as_copy=False),
                ).props("unelevated no-caps color=primary").classes("px-4")

    _rebuild_saved_list()
    if view_mode["open"]:
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()


def _enforcement_tile(title: str, desc: str, value: bool, on_toggle: Callable[[bool], None]) -> None:
    with ui.row().classes("nd-subcard p-3 items-start justify-between gap-2 no-wrap").tooltip(desc):
        with ui.column().classes("gap-0.5"):
            ui.label(title).classes("text-xs font-semibold")
            ui.label(desc).classes("text-[11px] nd-muted leading-snug")
        ui.switch(value=value, on_change=lambda e: on_toggle(bool(e.value))).props("dense color=primary").tooltip(desc)
