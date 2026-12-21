"""Reverse Proxy & Load Balancer Use Case SPA builder (L7 HTTP/HTTPS & L4 TCP/UDP Stream)."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import ui

from app.builder import build_reverse_proxy_declaration
from app.github_sync import resync_entity_from_github
from app.store import RedisStore, normalize_deployment_ui_state_to_uuids
from app.ui.deployment_graph import render_deployment_graph_workspace
from app.ui.theme import (
    LiveJsonPanel,
    build_uuid_multiselect_options,
    build_uuid_select_options,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_njs_hooks_editor,
    render_saved_redis_sidebar,
    render_tls_listener_fields,
    select_opts_with_value,
)


def default_rplb_state() -> dict[str, Any]:
    return {
        "deployment_id": "",
        "deployment_name": "",
        "deployment_description": "",
        "http_njs": [],
        "http_upstreams": [
            {
                "name": "app_backend_pool",
                "resolver": "",
                "sticky_cookie": "srv_id",
                "sticky_expires": "1h",
                "sticky_domain": "",
                "sticky_path": "/",
                "origins": [
                    {
                        "server": "10.0.10.11:8080",
                        "weight": 2,
                        "max_fails": 2,
                        "fail_timeout": "10s",
                        "max_conns": 0,
                        "slow_start": "10s",
                        "backup": False,
                    },
                    {
                        "server": "10.0.10.12:8080",
                        "weight": 1,
                        "max_fails": 2,
                        "fail_timeout": "10s",
                        "max_conns": 0,
                        "slow_start": "10s",
                        "backup": False,
                    },
                ],
            }
        ],
        "http_servers": [
            {
                "name": "web_edge_proxy",
                "names": "app.example.com, www.example.com",
                "resolver": "",
                "listen": {
                    "address": "80",
                    "http2": False,
                    "tls_enabled": False,
                    "certificate": "",
                    "key": "",
                    "ciphers": "",
                    "protocols": ["TLSv1.2", "TLSv1.3"],
                    "mtls_profile": "",
                },
                "client_auth_profiles": [],
                "authorization_profile": "",
                "waf": {
                    "enabled": False,
                    "policy": "",
                    "log_enabled": False,
                    "log_profile_name": "",
                    "log_destination": "syslog:server=127.0.0.1:514",
                },
                "log_profile": "",
                "log": {
                    "access_destination": "",
                    "access_format": "combined",
                    "error_destination": "",
                    "error_level": "info",
                },
                "njs": [],
                "locations": [
                    {
                        "uri": "/",
                        "urimatch": "prefix",
                        "upstream": "http://app_backend_pool",
                        "health_check": {
                            "enabled": True,
                            "uri": "/healthz",
                            "interval": 5,
                            "fails": 2,
                            "passes": 1,
                        },
                        "rate_limit_profile": "",
                        "rate_limit_httpcode": 429,
                        "rate_limit_burst": 10,
                        "rate_limit_delay": 0,
                        "client_auth_profiles": [],
                        "server_auth_profile": "",
                        "authorization_profile": "",
                        "cache_profile": "",
                        "log_profile": "",
                        "waf": {
                            "enabled": False,
                            "policy": "",
                        },
                        "njs": [],
                        "headers": {
                            "to_server_set": [{"name": "X-Forwarded-Proto", "value": "$scheme"}],
                            "to_server_delete": [],
                            "to_client_add": [{"name": "X-Served-By", "value": "nginx-plus-edge"}],
                            "to_client_replace": [],
                            "to_client_delete": [],
                        },
                    }
                ],
            }
        ],
    }


def render_rplb_view(
    store: RedisStore,
    initial_deployment: dict[str, Any] | None,
    on_saved: Callable[[str], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    saved_container: Any | None = None,
) -> None:
    """Render the HTTP / HTTPS Reverse Proxy & Load Balancer builder."""
    state = default_rplb_state()
    if initial_deployment and initial_deployment.get("use_case") == "reverse_proxy":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
            for k, v in saved_ui.items():
                if k not in ("layer4_upstreams", "layer4_servers"):
                    state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    has_initial = bool(initial_deployment and initial_deployment.get("use_case") == "reverse_proxy")
    view_mode: dict[str, Any] = {"open": has_initial, "graph": False}
    graph_state: dict[str, Any] = {"selected_node": None, "direction": "lr"}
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
                        ui.icon("alt_route", size="18px").classes("text-emerald-500")
                        ui.label(
                            f"Edit Reverse Proxy / LB Deployment: {state.get('deployment_name') or 'Untitled'}"
                        ).classes("text-sm font-bold")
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
        render_deployment_graph_workspace(
            container=right_pane,
            use_case="reverse_proxy",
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

    def _switch_to_graph_mode() -> None:
        view_mode.update({"open": True, "graph": True})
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
                    title="Reverse Proxy & Load Balancer Builder",
                    subtitle="Configure HTTP/HTTPS virtual servers, origin pools, session stickiness, active health checks, headers, and security profiles.",
                    icon="alt_route",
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
        state.update(default_rplb_state())
        view_mode.update({"open": True, "graph": False})
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _populate_state_from_deployment(fresh: dict[str, Any]) -> None:
        state.clear()
        state.update(default_rplb_state())
        saved_ui = copy.deepcopy(fresh.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
        for k, v in saved_ui.items():
            if k not in ("layer4_upstreams", "layer4_servers"):
                state[k] = v
        state["deployment_id"] = fresh["id"]
        state["deployment_name"] = fresh.get("name", state["deployment_name"])
        state["deployment_description"] = fresh.get("description", "")

    def _load_saved_deployment(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        _populate_state_from_deployment(fresh)
        view_mode.update({"open": True, "graph": False})
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _open_saved_deployment_graph(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        _populate_state_from_deployment(fresh)
        view_mode.update({"open": True, "graph": True})
        graph_state["selected_node"] = None
        _rebuild_saved_list()
        _mount_graph_pane()

    def _clone_saved_deployment(rec: dict[str, Any]) -> None:
        fresh = store.get_deployment(rec["id"]) or rec
        state.clear()
        state.update(default_rplb_state())
        saved_ui = copy.deepcopy(fresh.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
        for k, v in saved_ui.items():
            if k not in ("layer4_upstreams", "layer4_servers"):
                state[k] = v
        existing_names = [it.get("name", "") for it in store.list_deployments("reverse_proxy")]
        state["deployment_id"] = ""
        state["deployment_name"] = next_clone_name(
            fresh.get("name", state["deployment_name"]),
            existing_names=existing_names,
            counters=get_clone_counters(saved_container),
            counter_key=f"rplb:{fresh['id']}",
        )
        state["deployment_description"] = fresh.get("description", "")
        view_mode.update({"open": True, "graph": False})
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
        ui.notify("Reverse Proxy / LB deployment deleted from Redis.", type="info")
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
        ui.notify(f"Deleted {len(dids)} Reverse Proxy / LB deployment(s) from Redis.", type="info")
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
            compiled = build_reverse_proxy_declaration(state, store)
            saved = store.save_deployment(
                name=target_name,
                use_case="reverse_proxy",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=target_id,
            )
            state["deployment_id"] = saved["id"]
            state["deployment_name"] = saved["name"]
            verb = "Updated" if is_update else "Saved"
            ui.notify(f"{verb} Reverse Proxy / LB '{saved['name']}' (ID: {saved['id'][:8]}...)", type="positive")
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
            items = store.list_deployments("reverse_proxy")
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="Reverse Proxy / LB Deployments",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new Reverse Proxy / LB Deployment",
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
                    "type_badge": "LB / RP",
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
                    "delete_kind_label": "Reverse Proxy / LB deployment",
                    "on_delete": lambda did=item["id"]: _delete_saved_deployment(did),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="Reverse Proxy / LB Deployments — select or click Add",
            entries=entries,
            empty_message="No Reverse Proxy / LB deployments stored in Redis yet. Click Add above to create one.",
            on_add=_on_add,
            add_tooltip="Add a new Reverse Proxy / LB Deployment",
            on_bulk_delete=_bulk_delete_deployments,
        )

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        preview: LiveJsonPanel = shell_refs["preview"]
        ep = f"/api/v1/deployments/{state['deployment_id']}/declaration" if state["deployment_id"] else ""
        try:
            decl = build_reverse_proxy_declaration(state, store)
            preview.update_preview(payload=decl, error=None, endpoint_url=ep)
        except Exception as exc:
            preview.update_preview(
                payload=getattr(exc, "draft_declaration", None),
                error=format_ui_error(exc).removeprefix("Validation error: "),
                endpoint_url=ep,
            )

    def _rebuild_form() -> None:
        if not _ensure_right_pane() or shell_refs["form_col"] is None:
            return
        form_col = shell_refs["form_col"]
        form_col.clear()
        http_loc_upstream_selects: list[tuple[dict[str, Any], ui.select]] = []

        def _http_url_opts() -> list[str]:
            names = list(dict.fromkeys(str(u.get("name") or "").strip() for u in state["http_upstreams"] if str(u.get("name") or "").strip()))
            return [f"http://{n}" for n in names] + [f"https://{n}" for n in names]

        def _on_http_upstream_rename(up_obj: dict[str, Any], new_raw: str) -> None:
            old_name = str(up_obj.get("name") or "").strip()
            new_name = str(new_raw or "").strip()
            up_obj["name"] = new_raw
            if old_name and new_name:
                for srv_item in state["http_servers"]:
                    for lc in srv_item.get("locations") or []:
                        if lc.get("upstream") == f"http://{old_name}":
                            lc["upstream"] = f"http://{new_name}"
                        elif lc.get("upstream") == f"https://{old_name}":
                            lc["upstream"] = f"https://{new_name}"
            base_urls = _http_url_opts()
            for lc, sel_w in http_loc_upstream_selects:
                opts_l, val_l = select_opts_with_value(base_urls, lc.get("upstream", ""))
                sel_w.set_options(opts_l, value=val_l)
            _refresh_preview()

        def _on_http_upstream_delete(idx_del: int) -> None:
            removed_name = str((state["http_upstreams"].pop(idx_del) or {}).get("name") or "").strip()
            rem_names = [str(u.get("name") or "").strip() for u in state["http_upstreams"] if str(u.get("name") or "").strip()]
            for srv_item in state["http_servers"]:
                for lc in srv_item.get("locations") or []:
                    if removed_name and lc.get("upstream") in (f"http://{removed_name}", f"https://{removed_name}"):
                        scheme = "https" if str(lc.get("upstream", "")).startswith("https://") else "http"
                        lc["upstream"] = f"{scheme}://{rem_names[0]}" if len(rem_names) == 1 else ""
            _rebuild_form()
            _refresh_preview()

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
            all_certs = store.list_profiles("certificates")
            cert_recs = [p for p in all_certs if p.get("subtype") == "certificate"]
            key_recs = [p for p in all_certs if p.get("subtype") == "key"]
            cache_recs = store.list_profiles("cache")
            http_log_recs = [p for p in store.list_profiles("logging") if p.get("subtype") != "stream"]
            njs_recs = store.list_profiles("njs")
        except Exception:
            client_auth_recs = mtls_auth_recs = server_auth_recs = authz_recs = rl_recs = []
            resolver_recs = waf_policy_recs = cert_recs = key_recs = cache_recs = http_log_recs = njs_recs = []

        http_pool_names = [u.get("name", "") for u in state["http_upstreams"] if u.get("name")]
        upstream_url_opts = (
            [f"http://{n}" for n in http_pool_names] + [f"https://{n}" for n in http_pool_names]
        )

        cur_dep_rec = store.get_deployment(state["deployment_id"]) if state.get("deployment_id") else None

        with form_col:
            if cur_dep_rec:
                render_git_origin_banner(
                    cur_dep_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "Reverse Proxy / LB Deployment",
                    cur_dep_rec.get("name", ""),
                    lambda did=cur_dep_rec["id"]: _resync_saved_deployment(did),
                    can_resync=store.is_github_enabled(),
                )
            # Metadata Bar
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Deployment Metadata").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    if state["deployment_id"]:
                        nd_badge(f"Deployment ID: {state['deployment_id']}", variant="emerald", extra_classes="font-mono text-xs")
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Deployment Name *",
                        value=state["deployment_name"],
                        on_change=lambda e: state.update({"deployment_name": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Human-readable deployment title stored in Redis (e.g. Web App Reverse Proxy & Load Balancer)."
                    )
                    ui.input(
                        "Description",
                        value=state["deployment_description"],
                        on_change=lambda e: state.update({"deployment_description": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional summary notes describing this Reverse Proxy / Load Balancer topology."
                    )

            with ui.column().classes("w-full gap-4"):
                # ---------------- HTTP UPSTREAMS ----------------
                with ui.card().classes("nd-card w-full p-5 gap-3"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("1. HTTP Upstream Pools").classes(
                            "text-sm font-bold uppercase tracking-wider text-emerald-500"
                        )
                        ui.button(
                            "Add Upstream Pool",
                            icon="add",
                            on_click=lambda: (
                                state["http_upstreams"].append(
                                    {
                                        "name": f"backend_pool_{len(state['http_upstreams']) + 1}",
                                        "resolver": "",
                                        "sticky_cookie": "",
                                        "sticky_expires": "",
                                        "sticky_domain": "",
                                        "sticky_path": "/",
                                        "origins": [
                                            {
                                                "server": "10.0.20.10:8080",
                                                "weight": 1,
                                                "max_fails": 1,
                                                "fail_timeout": "10s",
                                                "max_conns": 0,
                                                "slow_start": "0",
                                                "backup": False,
                                            }
                                        ],
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")

                    for u_idx, up in enumerate(state["http_upstreams"]):
                        with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                            with ui.row().classes("w-full items-center justify-between gap-2"):
                                ui.input(
                                    "Upstream Pool Name *",
                                    value=up["name"],
                                    on_change=lambda e, u=up: _on_http_upstream_rename(u, e.value),
                                ).props("outlined dense").classes("w-56").tooltip(
                                    "Unique NGINX HTTP upstream block name referenced by locations as http://<name> or https://<name> (e.g. app_backend_pool)."
                                )
                                up_res_opts, up_res_val = build_uuid_select_options(
                                    resolver_recs, up.get("resolver", ""), empty_label="(None)"
                                )
                                up["resolver"] = up_res_val or ""
                                ui.select(
                                    options=up_res_opts,
                                    label="DNS Resolver Profile (Redis)",
                                    value=up_res_val or "",
                                    on_change=lambda e, u=up: (u.update({"resolver": e.value or ""}), _refresh_preview()),
                                ).props("outlined dense").classes("flex-1").tooltip(
                                    "Required when origin servers use FQDNs instead of static IP addresses so NGINX Plus re-resolves DNS dynamically."
                                )
                                ui.input(
                                    "Sticky Session Cookie (optional)",
                                    placeholder="srv_id",
                                    value=up.get("sticky_cookie", ""),
                                    on_change=lambda e, u=up: (u.update({"sticky_cookie": e.value}), _refresh_preview()),
                                ).props("outlined dense").classes("w-48").tooltip(
                                    "Optional session-affinity cookie name pinning client sessions to the same upstream origin (`sticky cookie <name>`; e.g. srv_id)."
                                )
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, i=u_idx: _on_http_upstream_delete(i),
                                ).props("flat dense round color=negative")

                            # Origins list
                            with ui.row().classes("w-full items-center justify-between"):
                                ui.label("Origin Servers").classes("text-xs font-semibold nd-muted")
                                ui.button(
                                    "Add Origin",
                                    icon="add",
                                    on_click=lambda _, u=up: (
                                        u["origins"].append(
                                            {
                                                "server": "10.0.10.20:8080",
                                                "weight": 1,
                                                "max_fails": 1,
                                                "fail_timeout": "10s",
                                                "max_conns": 0,
                                                "slow_start": "0",
                                                "backup": False,
                                            }
                                        ),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("flat dense no-caps size=xs color=primary")

                            for o_idx, orig in enumerate(up["origins"]):
                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    ui.input(
                                        "Server (IP:port / FQDN:port) *",
                                        value=orig["server"],
                                        on_change=lambda e, o=orig: (o.update({"server": e.value}), _refresh_preview()),
                                    ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                        "Backend origin socket address as IPv4:port, [IPv6]:port, or FQDN:port (e.g. 10.0.10.11:8080 or api-1.internal:8443)."
                                    )
                                    ui.number(
                                        "Weight",
                                        min=1,
                                        value=orig["weight"],
                                        on_change=lambda e, o=orig: (
                                            o.update({"weight": int(e.value or 1)}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-20").tooltip(
                                        "Relative load-balancing weight; higher numbers receive proportionally more requests (default 1, e.g. 2)."
                                    )
                                    ui.number(
                                        "Max Fails",
                                        min=0,
                                        value=orig["max_fails"],
                                        on_change=lambda e, o=orig: (
                                            o.update({"max_fails": int(e.value or 0)}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-24").tooltip(
                                        "Unanswered connection attempts within Fail Timeout before marking origin unavailable (0 disables passive check, e.g. 2)."
                                    )
                                    ui.input(
                                        "Fail Timeout",
                                        value=orig["fail_timeout"],
                                        on_change=lambda e, o=orig: (
                                            o.update({"fail_timeout": e.value}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-24").tooltip(
                                        "Window to count Max Fails and duration the origin stays marked unavailable (e.g. 10s, 30s)."
                                    )
                                    ui.input(
                                        "Slow Start",
                                        value=orig["slow_start"],
                                        on_change=lambda e, o=orig: (
                                            o.update({"slow_start": e.value}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-24").tooltip(
                                        "NGINX Plus ramp-up time for a recovered origin to gradually reach full weight (e.g. 10s, 30s, or 0 to disable)."
                                    )
                                    ui.checkbox(
                                        "Backup",
                                        value=orig["backup"],
                                        on_change=lambda e, o=orig: (
                                            o.update({"backup": bool(e.value)}),
                                            _refresh_preview(),
                                        ),
                                    ).tooltip("Send traffic to this origin only when all non-backup primary origins are unavailable.")
                                    if len(up["origins"]) > 1:
                                        ui.button(
                                            icon="remove_circle_outline",
                                            on_click=lambda _, u=up, i=o_idx: (
                                                u["origins"].pop(i),
                                                _rebuild_form(),
                                                _refresh_preview(),
                                            ),
                                        ).props("flat dense round size=sm color=negative")

                # ---------------- HTTP SERVERS & LOCATIONS ----------------
                with ui.card().classes("nd-card w-full p-5 gap-4"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("2. HTTP / HTTPS Virtual Servers & Routing Locations").classes(
                            "text-sm font-bold uppercase tracking-wider text-emerald-500"
                        )
                        ui.button(
                            "Add Virtual Server",
                            icon="add",
                            on_click=lambda: (
                                state["http_servers"].append(
                                    copy.deepcopy(default_rplb_state()["http_servers"][0])
                                    | {"name": f"http_srv_{len(state['http_servers']) + 1}"}
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")

                    for s_idx, srv in enumerate(state["http_servers"]):
                        with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                            with ui.row().classes("w-full items-center justify-between gap-2"):
                                ui.input(
                                    "Server Identifier *",
                                    value=srv["name"],
                                    on_change=lambda e, s=srv: (s.update({"name": e.value}), _refresh_preview()),
                                ).props("outlined dense").classes("w-48").tooltip(
                                    "Unique NGINX virtual server block identifier (alphanumeric, '-', '_'; e.g. web_edge_proxy)."
                                )
                                ui.input(
                                    "Server Names / FQDNs (comma-separated)",
                                    value=(
                                        ", ".join(srv["names"])
                                        if isinstance(srv["names"], list)
                                        else srv["names"]
                                    ),
                                    on_change=lambda e, s=srv: (s.update({"names": e.value}), _refresh_preview()),
                                ).props("outlined dense").classes("flex-1").tooltip(
                                    "Comma-separated domain names matched against the HTTP Host header (e.g. app.example.com, www.example.com)."
                                )
                                srv_res_opts, srv_res_val = build_uuid_select_options(
                                    resolver_recs, srv.get("resolver", ""), empty_label="(None)"
                                )
                                srv["resolver"] = srv_res_val or ""
                                ui.select(
                                    options=srv_res_opts,
                                    label="DNS Resolver",
                                    value=srv_res_val or "",
                                    on_change=lambda e, s=srv: (s.update({"resolver": e.value or ""}), _refresh_preview()),
                                ).props("outlined dense").classes("w-44").tooltip(
                                    "Optional DNS Resolver profile from Redis attached to this virtual server."
                                )
                                if len(state["http_servers"]) > 1:
                                    ui.button(
                                        icon="delete_outline",
                                        on_click=lambda _, i=s_idx: (
                                            state["http_servers"].pop(i),
                                            _rebuild_form(),
                                            _refresh_preview(),
                                        ),
                                    ).props("flat dense round color=negative")

                            # Listener & Server Security
                            srv_listener_row = ui.row().classes("w-full items-center gap-3 flex-wrap")
                            srv_tls_holder = ui.column().classes("w-full")

                            def _render_srv_tls(s_obj: dict[str, Any] = srv, holder: Any = srv_tls_holder) -> None:
                                holder.clear()
                                if s_obj["listen"].get("tls_enabled"):
                                    with holder:
                                        render_tls_listener_fields(
                                            listen_dict=s_obj["listen"],
                                            cert_names=cert_recs,
                                            key_names=key_recs,
                                            mtls_names=mtls_auth_recs,
                                            on_change=_refresh_preview,
                                        )

                            with srv_listener_row:
                                ui.input(
                                    "Listen Address/Port",
                                    placeholder="80 or 0.0.0.0:443",
                                    value=srv["listen"]["address"],
                                    on_change=lambda e, s=srv: (
                                        s["listen"].update({"address": e.value}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("w-44").tooltip(
                                    "Port or IP:port where this virtual server listens (e.g. 80, 443, 0.0.0.0:8443)."
                                )
                                ui.checkbox(
                                    "HTTP/2",
                                    value=srv["listen"]["http2"],
                                    on_change=lambda e, s=srv: (
                                        s["listen"].update({"http2": bool(e.value)}),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Enable HTTP/2 protocol support (`http2 on;`) on this virtual server.")
                                ui.switch(
                                    "TLS Termination",
                                    value=srv["listen"]["tls_enabled"],
                                    on_change=lambda e, s=srv, h=srv_tls_holder: (
                                        s["listen"].update({"tls_enabled": bool(e.value)}),
                                        _render_srv_tls(s, h),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Enable HTTPS TLS termination (Certificate, Private Key, TLS Protocols & Ciphers).")
                                waf_opts, waf_val = build_uuid_select_options(
                                    waf_policy_recs,
                                    srv["waf"].get("policy", "") if srv["waf"].get("enabled") else "",
                                    empty_label="(Disabled)",
                                )
                                if srv["waf"].get("enabled"):
                                    srv["waf"]["policy"] = waf_val or ""
                                ui.select(
                                    options=waf_opts,
                                    label="Server WAF Policy (Redis)",
                                    value=waf_val or "",
                                    on_change=lambda e, s=srv: (
                                        s["waf"].update({"enabled": bool(e.value), "policy": e.value or ""}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                    "Optional server-wide F5 WAF Policy from Redis protecting all locations in this server."
                                )
                                srv_log_opts, srv_log_val = build_uuid_select_options(
                                    http_log_recs, srv.get("log_profile", ""), empty_label="(None)"
                                )
                                srv["log_profile"] = srv_log_val or ""
                                ui.select(
                                    options=srv_log_opts,
                                    label="Server Log Profile (Redis)",
                                    value=srv_log_val or "",
                                    on_change=lambda e, s=srv: (
                                        s.update({"log_profile": e.value or ""}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                    "Optional HTTP Log Profile from Redis configuring access_log and error_log on this virtual server."
                                )

                            _render_srv_tls()

                            with ui.expansion(
                                "Server NGINX JavaScript (njs) Hooks (js_set, js_preload_object)",
                                icon="code",
                                value=bool(srv.get("njs")),
                            ).classes("w-full text-xs"):
                                with ui.column().classes("w-full pt-2"):
                                    render_njs_hooks_editor(
                                        hooks_list=srv.setdefault("njs", []),
                                        scope="server",
                                        njs_profile_names=njs_recs,
                                        on_change=_refresh_preview,
                                        heading="Server-Level njs Hooks (servers[].njs)",
                                        add_label="Add Server Hook",
                                    )

                            # Locations inside Server
                            ui.separator()
                            with ui.row().classes("w-full items-center justify-between"):
                                ui.label(f"Routing Locations ({len(srv['locations'])})").classes("text-xs font-bold uppercase nd-muted")
                                ui.button(
                                    "Add Location",
                                    icon="add",
                                    on_click=lambda _, s=srv: (
                                        s["locations"].append(
                                            {
                                                "uri": "/api",
                                                "urimatch": "prefix",
                                                "upstream": upstream_url_opts[0] if upstream_url_opts else "",
                                                "health_check": {"enabled": False, "uri": "/", "interval": 5, "fails": 1, "passes": 1},
                                                "rate_limit_profile": "",
                                                "rate_limit_httpcode": 429,
                                                "rate_limit_burst": 0,
                                                "rate_limit_delay": 0,
                                                "client_auth_profiles": [],
                                                "server_auth_profile": "",
                                                "authorization_profile": "",
                                                "cache_profile": "",
                                                "log_profile": "",
                                                "waf": {"enabled": False, "policy": ""},
                                                "njs": [],
                                                "headers": {
                                                    "to_server_set": [],
                                                    "to_server_delete": [],
                                                    "to_client_add": [],
                                                    "to_client_replace": [],
                                                    "to_client_delete": [],
                                                },
                                            }
                                        ),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("flat dense no-caps size=sm color=primary")

                            for l_idx, loc in enumerate(srv["locations"]):
                                with ui.column().classes("w-full border border-slate-500/20 rounded-lg p-3 gap-2"):
                                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                        ui.select(
                                            options=["prefix", "exact", "best", "regex", "iregex"],
                                            label="Match Modifier",
                                            value=loc.get("urimatch", "prefix"),
                                            on_change=lambda e, lc=loc: (lc.update({"urimatch": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-36").tooltip(
                                            "NGINX location modifier: 'prefix' (none), 'exact' (=), 'best' (^~), 'regex' (~), or 'iregex' (~*)."
                                        )
                                        ui.input(
                                            "Location URI *",
                                            value=loc["uri"],
                                            on_change=lambda e, lc=loc: (lc.update({"uri": e.value}), _refresh_preview()),
                                        ).props("outlined dense").classes("w-40").tooltip(
                                            "Request URI path or regex pattern matched by this location (e.g. /, /api, or ^/static/.*\\.js$)."
                                        )
                                        lu_opts, lu_val = select_opts_with_value(upstream_url_opts, loc.get("upstream", ""))
                                        loc_up_sel = (
                                            ui.select(
                                                options=lu_opts,
                                                label="Target Upstream (http:// or https://) *",
                                                value=lu_val,
                                                new_value_mode="add-unique",
                                                on_change=lambda e, lc=loc: (lc.update({"upstream": e.value or ""}), _refresh_preview()),
                                            )
                                            .props("outlined dense")
                                            .classes("flex-1 min-w-[200px]")
                                            .tooltip(
                                                "proxy_pass upstream URL referencing a defined HTTP Upstream Pool (e.g. http://app_backend_pool or https://app_backend_pool)."
                                            )
                                        )
                                        http_loc_upstream_selects.append((loc, loc_up_sel))
                                        if len(srv["locations"]) > 1:
                                            ui.button(
                                                icon="delete_outline",
                                                on_click=lambda _, s=srv, i=l_idx: (
                                                    s["locations"].pop(i),
                                                    _rebuild_form(),
                                                    _refresh_preview(),
                                                ),
                                            ).props("flat dense round size=sm color=negative")

                                    # Attach Redis Profiles per Location (by UUID)
                                    cauth_opts_map, cauth_vals = build_uuid_multiselect_options(
                                        client_auth_recs, loc.get("client_auth_profiles", [])
                                    )
                                    loc["client_auth_profiles"] = cauth_vals
                                    az_opts, az_val = build_uuid_select_options(
                                        authz_recs, loc.get("authorization_profile", ""), empty_label="(None)"
                                    )
                                    loc["authorization_profile"] = az_val or ""
                                    rl_opts, rl_val = build_uuid_select_options(
                                        rl_recs, loc.get("rate_limit_profile", ""), empty_label="(None)"
                                    )
                                    loc["rate_limit_profile"] = rl_val or ""
                                    wf_opts, wf_val = build_uuid_select_options(
                                        waf_policy_recs,
                                        loc.get("waf", {}).get("policy", "") if loc.get("waf", {}).get("enabled") else "",
                                        empty_label="(None)",
                                    )
                                    if loc.get("waf", {}).get("enabled"):
                                        loc["waf"]["policy"] = wf_val or ""
                                    sa_opts, sa_val = build_uuid_select_options(
                                        server_auth_recs, loc.get("server_auth_profile", ""), empty_label="(None)"
                                    )
                                    loc["server_auth_profile"] = sa_val or ""
                                    ca_opts, ca_val = build_uuid_select_options(
                                        cache_recs, loc.get("cache_profile", ""), empty_label="(None)"
                                    )
                                    loc["cache_profile"] = ca_val or ""
                                    loc_log_opts, loc_log_val = build_uuid_select_options(
                                        http_log_recs, loc.get("log_profile", ""), empty_label="(None)"
                                    )
                                    loc["log_profile"] = loc_log_val or ""

                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.select(
                                            options=cauth_opts_map,
                                            label="Client Auth (Redis)",
                                            multiple=True,
                                            value=cauth_vals,
                                            on_change=lambda e, lc=loc: (
                                                lc.update({"client_auth_profiles": list(e.value or [])}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense use-chips").classes("flex-1 min-w-[160px]").tooltip(
                                            "Optional Client Authentication profiles from Redis (JWT, OIDC, mTLS) enforced on this location."
                                        )
                                        ui.select(
                                            options=az_opts,
                                            label="Authorization (Redis)",
                                            value=az_val or "",
                                            on_change=lambda e, lc=loc: (
                                                lc.update({"authorization_profile": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-44").tooltip(
                                            "Optional JWT Claims Authorization profile from Redis enforced on this location."
                                        )
                                        ui.select(
                                            options=rl_opts,
                                            label="Rate Limit (Redis)",
                                            value=rl_val or "",
                                            on_change=lambda e, lc=loc: (
                                                lc.update({"rate_limit_profile": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-44").tooltip(
                                            "Optional Rate Limiting zone profile from Redis throttling requests on this location."
                                        )
                                        ui.select(
                                            options=wf_opts,
                                            label="Location WAF (Redis)",
                                            value=wf_val or "",
                                            on_change=lambda e, lc=loc: (
                                                lc["waf"].update({"enabled": bool(e.value), "policy": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-44").tooltip(
                                            "Optional location-specific F5 WAF Policy overriding or supplementing the server WAF policy."
                                        )

                                    with ui.expansion("Active Health Check, Upstream Auth, Cache, Logging & HTTP Headers", icon="settings_ethernet").classes("w-full text-xs"):
                                        with ui.column().classes("w-full gap-2 pt-2"):
                                            hc = loc.setdefault(
                                                "health_check",
                                                {"enabled": False, "uri": "/", "interval": 5, "fails": 1, "passes": 1},
                                            )
                                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                                ui.checkbox(
                                                    "Active Health Check",
                                                    value=hc["enabled"],
                                                    on_change=lambda e, h=hc: (
                                                        h.update({"enabled": bool(e.value)}),
                                                        _refresh_preview(),
                                                    ),
                                                ).tooltip("Enable NGINX Plus active out-of-band HTTP health probes (`health_check`) against the upstream pool.")
                                                ui.input(
                                                    "Probe URI",
                                                    value=hc["uri"],
                                                    on_change=lambda e, h=hc: (h.update({"uri": e.value}), _refresh_preview()),
                                                ).props("outlined dense").classes("w-36").tooltip(
                                                    "HTTP path probed periodically by NGINX Plus active health checks (e.g. /healthz, /ready)."
                                                )
                                                ui.number(
                                                    "Interval (s)",
                                                    min=1,
                                                    value=hc["interval"],
                                                    on_change=lambda e, h=hc: (
                                                        h.update({"interval": int(e.value or 5)}),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("outlined dense").classes("w-28").tooltip(
                                                    "Interval in seconds between active health check probes (e.g. 5)."
                                                )
                                                ui.select(
                                                    options=sa_opts,
                                                    label="Upstream Server Auth",
                                                    value=sa_val or "",
                                                    on_change=lambda e, lc=loc: (
                                                        lc.update({"server_auth_profile": e.value or ""}),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("outlined dense").classes("w-44").tooltip(
                                                    "Optional Upstream/SoT Auth profile from Redis injecting Bearer/Header/Basic credentials or mTLS into backend requests."
                                                )
                                                ui.select(
                                                    options=ca_opts,
                                                    label="Cache Zone",
                                                    value=ca_val or "",
                                                    on_change=lambda e, lc=loc: (
                                                        lc.update({"cache_profile": e.value or ""}),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("outlined dense").classes("w-40").tooltip(
                                                    "Optional Cache Profile from Redis enabling proxy_cache on this location."
                                                )
                                                ui.select(
                                                    options=loc_log_opts,
                                                    label="Location Log Profile",
                                                    value=loc_log_val or "",
                                                    on_change=lambda e, lc=loc: (
                                                        lc.update({"log_profile": e.value or ""}),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("outlined dense").classes("w-44").tooltip(
                                                    "Optional HTTP Log Profile from Redis overriding access_log / error_log on this specific location."
                                                )

                                            # Header manipulation quick editor
                                            hdrs = loc.setdefault(
                                                "headers",
                                                {
                                                    "to_server_set": [],
                                                    "to_server_delete": [],
                                                    "to_client_add": [],
                                                    "to_client_replace": [],
                                                    "to_client_delete": [],
                                                },
                                            )
                                            with ui.row().classes("w-full items-center justify-between"):
                                                ui.label("Request Headers").classes("text-xs font-semibold")
                                                ui.button(
                                                    "Add Request Header",
                                                    icon="add",
                                                    on_click=lambda _, hd=hdrs: (
                                                        hd["to_server_set"].append({"name": "X-Real-IP", "value": "$remote_addr"}),
                                                        _rebuild_form(),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("flat dense no-caps size=xs color=primary")
                                            for h_idx, h_item in enumerate(hdrs["to_server_set"]):
                                                with ui.row().classes("w-full items-center gap-2"):
                                                    ui.input(
                                                        "Header Name",
                                                        value=h_item["name"],
                                                        on_change=lambda e, hi=h_item: (hi.update({"name": e.value}), _refresh_preview()),
                                                    ).props("outlined dense").classes("w-48").tooltip(
                                                        "HTTP request header name forwarded to the upstream via proxy_set_header (e.g. X-Forwarded-Proto, X-Real-IP)."
                                                    )
                                                    ui.input(
                                                        "Value / NGINX Variable",
                                                        value=h_item["value"],
                                                        on_change=lambda e, hi=h_item: (hi.update({"value": e.value}), _refresh_preview()),
                                                    ).props("outlined dense").classes("flex-1").tooltip(
                                                        "Static string or NGINX variable assigned to the upstream request header (e.g. $scheme, $remote_addr, $host)."
                                                    )
                                                    ui.button(
                                                        icon="close",
                                                        on_click=lambda _, hd=hdrs, i=h_idx: (
                                                            hd["to_server_set"].pop(i),
                                                            _rebuild_form(),
                                                            _refresh_preview(),
                                                        ),
                                                    ).props("flat dense round size=xs color=negative")

                                            with ui.row().classes("w-full items-center justify-between"):
                                                ui.label("Response Headers").classes("text-xs font-semibold")
                                                ui.button(
                                                    "Add Response Header",
                                                    icon="add",
                                                    on_click=lambda _, hd=hdrs: (
                                                        hd["to_client_add"].append({"name": "Strict-Transport-Security", "value": "max-age=31536000"}),
                                                        _rebuild_form(),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("flat dense no-caps size=xs color=primary")
                                            for h_idx, h_item in enumerate(hdrs["to_client_add"]):
                                                with ui.row().classes("w-full items-center gap-2"):
                                                    ui.input(
                                                        "Header Name",
                                                        value=h_item["name"],
                                                        on_change=lambda e, hi=h_item: (hi.update({"name": e.value}), _refresh_preview()),
                                                    ).props("outlined dense").classes("w-48").tooltip(
                                                        "HTTP response header returned to clients via add_header (e.g. X-Served-By, Strict-Transport-Security)."
                                                    )
                                                    ui.input(
                                                        "Value",
                                                        value=h_item["value"],
                                                        on_change=lambda e, hi=h_item: (hi.update({"value": e.value}), _refresh_preview()),
                                                    ).props("outlined dense").classes("flex-1").tooltip(
                                                        "Response header value or NGINX variable (e.g. nginx-plus-edge, max-age=31536000)."
                                                    )
                                                    ui.button(
                                                        icon="close",
                                                        on_click=lambda _, hd=hdrs, i=h_idx: (
                                                            hd["to_client_add"].pop(i),
                                                            _rebuild_form(),
                                                            _refresh_preview(),
                                                        ),
                                                    ).props("flat dense round size=xs color=negative")

                                            ui.separator()
                                            render_njs_hooks_editor(
                                                hooks_list=loc.setdefault("njs", []),
                                                scope="location",
                                                njs_profile_names=njs_recs,
                                                on_change=_refresh_preview,
                                                heading="Location NGINX JavaScript (njs) Hooks (locations[].njs)",
                                                add_label="Add Location Hook",
                                            )

                # ---------------- GLOBAL HTTP NGINX JAVASCRIPT (njs) ----------------
                with ui.card().classes("nd-card w-full p-5 gap-3"):
                    ui.label("3. Global HTTP NGINX JavaScript (njs) Hooks").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    render_njs_hooks_editor(
                        hooks_list=state.setdefault("http_njs", []),
                        scope="http",
                        njs_profile_names=njs_recs,
                        on_change=_refresh_preview,
                        heading="HTTP Context Hooks (http.njs — js_set, js_preload_object)",
                        add_label="Add HTTP Hook",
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
