"""Stream (Layer 4 TCP & UDP) Use Case SPA builder for NGINX Declarative API v5.7."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import ui

from app.builder import build_stream_declaration
from app.github_sync import resync_entity_from_github
from app.store import RedisStore, normalize_deployment_ui_state_to_uuids
from app.ui.deployment_graph import render_deployment_graph_workspace
from app.ui.theme import (
    LiveJsonPanel,
    build_uuid_select_options,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_saved_redis_sidebar,
    render_tls_listener_fields,
)


def default_stream_state() -> dict[str, Any]:
    return {
        "deployment_id": "",
        "deployment_name": "",
        "deployment_description": "",
        "layer4_upstreams": [
            {
                "name": "postgres_tcp_pool",
                "resolver": "",
                "snippet_mode": "none",
                "snippet_content": "least_conn;",
                "snippet_url": "https://gitops.example.com/nginx/stream-upstream.conf",
                "snippet_server_auth": "",
                "origins": [
                    {
                        "server": "10.0.30.11:5432",
                        "weight": 2,
                        "max_fails": 2,
                        "fail_timeout": "10s",
                        "max_conns": 200,
                        "slow_start": "10s",
                        "backup": False,
                    },
                    {
                        "server": "10.0.30.12:5432",
                        "weight": 1,
                        "max_fails": 2,
                        "fail_timeout": "10s",
                        "max_conns": 200,
                        "slow_start": "10s",
                        "backup": True,
                    },
                ],
            },
            {
                "name": "dns_udp_pool",
                "resolver": "",
                "snippet_mode": "none",
                "snippet_content": "",
                "snippet_url": "",
                "snippet_server_auth": "",
                "origins": [
                    {
                        "server": "10.0.40.11:53",
                        "weight": 1,
                        "max_fails": 2,
                        "fail_timeout": "5s",
                        "max_conns": 0,
                        "slow_start": "0",
                        "backup": False,
                    },
                    {
                        "server": "10.0.40.12:53",
                        "weight": 1,
                        "max_fails": 2,
                        "fail_timeout": "5s",
                        "max_conns": 0,
                        "slow_start": "0",
                        "backup": False,
                    },
                ],
            },
        ],
        "layer4_servers": [
            {
                "name": "postgres_tcp_listener",
                "resolver": "",
                "log_profile": "",
                "upstream": "postgres_tcp_pool",
                "listen": {
                    "address": "5432",
                    "protocol": "tcp",
                    "tls_enabled": False,
                    "certificate": "",
                    "key": "",
                    "ciphers": "HIGH:!aNULL:!MD5",
                    "protocols": ["TLSv1.2", "TLSv1.3"],
                    "mtls_profile": "",
                },
                "snippet_mode": "none",
                "snippet_content": "proxy_connect_timeout 5s;\nproxy_timeout 60s;",
                "snippet_url": "https://gitops.example.com/nginx/stream-server.conf",
                "snippet_server_auth": "",
            },
            {
                "name": "dns_udp_listener",
                "resolver": "",
                "log_profile": "",
                "upstream": "dns_udp_pool",
                "listen": {
                    "address": "5353",
                    "protocol": "udp",
                    "tls_enabled": False,
                    "certificate": "",
                    "key": "",
                    "ciphers": "",
                    "protocols": ["TLSv1.2", "TLSv1.3"],
                    "mtls_profile": "",
                },
                "snippet_mode": "none",
                "snippet_content": "proxy_responses 1;\nproxy_timeout 3s;",
                "snippet_url": "",
                "snippet_server_auth": "",
            },
        ],
        "logformats": [],
    }


def render_stream_view(
    store: RedisStore,
    initial_deployment: dict[str, Any] | None,
    on_saved: Callable[[str], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    saved_container: Any | None = None,
) -> None:
    """Render the dedicated Layer 4 Stream (TCP & UDP) visual builder."""
    state = default_stream_state()
    if initial_deployment and initial_deployment.get("use_case") == "stream":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
            for k, v in saved_ui.items():
                state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    has_initial = bool(initial_deployment and initial_deployment.get("use_case") == "stream")
    view_mode: dict[str, Any] = {"open": has_initial, "graph": False}
    graph_state: dict[str, Any] = {"selected_node": None, "direction": "lr"}
    expansion_state: dict[int, bool] = {}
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
                        ui.icon("cable", size="18px").classes("text-emerald-500")
                        ui.label(f"Edit Stream Deployment: {state.get('deployment_name') or 'Untitled'}").classes(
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
        render_deployment_graph_workspace(
            container=right_pane,
            use_case="stream",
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
                    title="Stream Servers Builder (TCP / UDP)",
                    subtitle="Configure Layer 4 TCP & UDP listeners, upstream origin pools, TLS termination, dynamic DNS resolvers, and stream snippets.",
                    icon="cable",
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
        state.update(default_stream_state())
        expansion_state.clear()
        view_mode.update({"open": True, "graph": False})
        _rebuild_saved_list()
        _rebuild_form()
        _rebuild_actions()
        _refresh_preview()

    def _populate_state_from_deployment(fresh: dict[str, Any]) -> None:
        state.clear()
        state.update(default_stream_state())
        expansion_state.clear()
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
        state.update(default_stream_state())
        expansion_state.clear()
        saved_ui = copy.deepcopy(fresh.get("ui_state") or {})
        if saved_ui:
            normalize_deployment_ui_state_to_uuids(saved_ui, store)
        for k, v in saved_ui.items():
            state[k] = v
        existing_names = [it.get("name", "") for it in store.list_deployments("stream")]
        state["deployment_id"] = ""
        state["deployment_name"] = next_clone_name(
            fresh.get("name", state["deployment_name"]),
            existing_names=existing_names,
            counters=get_clone_counters(saved_container),
            counter_key=f"stream:{fresh['id']}",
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
        ui.notify("Stream deployment deleted from Redis.", type="info")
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
        ui.notify(f"Deleted {len(dids)} Stream deployment(s) from Redis.", type="info")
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
            compiled = build_stream_declaration(state, store)
            saved = store.save_deployment(
                name=target_name,
                use_case="stream",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=target_id,
            )
            state["deployment_id"] = saved["id"]
            state["deployment_name"] = saved["name"]
            verb = "Updated" if is_update else "Saved"
            ui.notify(f"{verb} Stream deployment '{saved['name']}' (ID: {saved['id'][:8]}...)", type="positive")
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
            items = store.list_deployments("stream")
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="Stream (TCP / UDP) Deployments",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new Stream Deployment",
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
                    "type_badge": "Stream",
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
                    "delete_kind_label": "Stream deployment",
                    "on_delete": lambda did=item["id"]: _delete_saved_deployment(did),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="Stream (TCP / UDP) Deployments — select or click Add",
            entries=entries,
            empty_message="No Stream (TCP / UDP) deployments stored in Redis yet. Click Add above to create one.",
            on_add=_on_add,
            add_tooltip="Add a new Stream Deployment",
            on_bulk_delete=_bulk_delete_deployments,
        )

    def _refresh_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        preview: LiveJsonPanel = shell_refs["preview"]
        ep = f"/api/v1/deployments/{state['deployment_id']}/declaration" if state["deployment_id"] else ""
        try:
            decl = build_stream_declaration(state, store)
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
        upstream_selects: list[tuple[dict[str, Any], ui.select]] = []

        def _current_pool_names() -> list[str]:
            return list(dict.fromkeys(str(u.get("name") or "").strip() for u in state["layer4_upstreams"] if str(u.get("name") or "").strip()))

        def _build_pool_options_for(cur_val: str) -> dict[str, str]:
            pools = _current_pool_names()
            opts: dict[str, str] = {"": "(Select Stream Upstream *)"} | {p: p for p in pools}
            if cur_val and cur_val not in opts:
                opts[cur_val] = f"{cur_val} (missing)"
            return opts

        def _on_upstream_rename(up_obj: dict[str, Any], new_raw: str) -> None:
            old_name = str(up_obj.get("name") or "").strip()
            new_name = str(new_raw or "").strip()
            up_obj["name"] = new_raw
            pools_now = _current_pool_names()
            for srv_item in state["layer4_servers"]:
                cur_target = str(srv_item.get("upstream") or "").strip()
                if (old_name and cur_target == old_name) or (len(pools_now) == 1 and cur_target not in pools_now):
                    srv_item["upstream"] = new_name
            for srv_item, sel_widget in upstream_selects:
                cur_t = str(srv_item.get("upstream") or "").strip()
                sel_widget.set_options(_build_pool_options_for(cur_t), value=cur_t)
            _refresh_preview()

        def _on_upstream_delete(idx_to_del: int) -> None:
            state["layer4_upstreams"].pop(idx_to_del)
            remaining = _current_pool_names()
            for srv_item in state["layer4_servers"]:
                if srv_item.get("upstream") not in remaining:
                    srv_item["upstream"] = remaining[0] if len(remaining) == 1 else ""
            _rebuild_form()
            _refresh_preview()

        try:
            all_auth = store.list_profiles("authentication")
            mtls_auth_recs = [
                p for p in all_auth if p.get("subtype") == "client" and (p.get("data") or {}).get("type") == "mtls"
            ]
            server_auth_recs = [p for p in all_auth if p.get("subtype") == "server"]
            resolver_recs = store.list_profiles("resolvers")
            all_certs = store.list_profiles("certificates")
            cert_recs = [p for p in all_certs if p.get("subtype") == "certificate"]
            key_recs = [p for p in all_certs if p.get("subtype") == "key"]
            stream_log_recs = [p for p in store.list_profiles("logging") if p.get("subtype") == "stream"]
        except Exception:
            mtls_auth_recs = server_auth_recs = resolver_recs = cert_recs = key_recs = stream_log_recs = []

        l4_pool_names = [u.get("name", "") for u in state["layer4_upstreams"] if u.get("name")]

        cur_dep_rec = store.get_deployment(state["deployment_id"]) if state.get("deployment_id") else None

        with form_col:
            if cur_dep_rec:
                render_git_origin_banner(
                    cur_dep_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "Stream Deployment",
                    cur_dep_rec.get("name", ""),
                    lambda did=cur_dep_rec["id"]: _resync_saved_deployment(did),
                    can_resync=store.is_github_enabled(),
                )
            # 1. Deployment Metadata
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Deployment Metadata").classes("text-sm font-bold uppercase tracking-wider text-emerald-500")
                    if state["deployment_id"]:
                        nd_badge(
                            f"Deployment ID: {state['deployment_id']}",
                            variant="emerald",
                            extra_classes="font-mono text-xs",
                        )
                with ui.row().classes("w-full gap-3"):
                    ui.input(
                        "Deployment Name *",
                        value=state["deployment_name"],
                        on_change=lambda e: state.update({"deployment_name": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Human-readable Stream deployment title stored in Redis (e.g. PostgreSQL & DNS Stream Cluster)."
                    )
                    ui.input(
                        "Description",
                        value=state["deployment_description"],
                        on_change=lambda e: state.update({"deployment_description": e.value}),
                    ).props("outlined dense").classes("flex-1").tooltip(
                        "Optional notes describing the TCP/UDP applications handled by this deployment."
                    )

            # 2. Stream Upstream Pools
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("1. Stream Upstream Pools").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    ui.button(
                        "Add Stream Upstream",
                        icon="add",
                        on_click=lambda: (
                            state["layer4_upstreams"].append(
                                {
                                    "name": f"stream_pool_{len(state['layer4_upstreams']) + 1}",
                                    "resolver": "",
                                    "snippet_mode": "none",
                                    "snippet_content": "",
                                    "snippet_url": "",
                                    "snippet_server_auth": "",
                                    "origins": [
                                        {
                                            "server": "10.0.30.20:5432",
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

                for u_idx, up in enumerate(state["layer4_upstreams"]):
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            ui.input(
                                "Upstream Pool Name * (alphanumeric/_/-)",
                                value=up["name"],
                                on_change=lambda e, u=up: _on_upstream_rename(u, e.value),
                            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                                "Unique NGINX stream upstream block identifier referenced by TCP/UDP listeners (e.g. postgres_tcp_pool, dns_udp_pool)."
                            )
                            up_res_opts, up_res_val = build_uuid_select_options(
                                resolver_recs, up.get("resolver", ""), empty_label="(None)"
                            )
                            up["resolver"] = up_res_val or ""
                            ui.select(
                                options=up_res_opts,
                                label="DNS Resolver Profile (from Redis)",
                                value=up_res_val or "",
                                on_change=lambda e, u=up: (u.update({"resolver": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-64").tooltip(
                                "Optional DNS Resolver profile from Redis enabling dynamic hostname re-resolution on stream origins."
                            )
                            if len(state["layer4_upstreams"]) > 1:
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, i=u_idx: _on_upstream_delete(i),
                                ).props("flat dense round color=negative")

                        with ui.row().classes("w-full items-center justify-between"):
                            ui.label("Backend TCP / UDP Origin Servers").classes("text-xs font-semibold nd-muted")
                            ui.button(
                                "Add Origin",
                                icon="add",
                                on_click=lambda _, u=up: (
                                    u["origins"].append(
                                        {
                                            "server": "10.0.30.25:5432",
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
                                    "Origin host:port *",
                                    value=orig["server"],
                                    on_change=lambda e, o=orig: (o.update({"server": e.value}), _refresh_preview()),
                                ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                    "Backend TCP or UDP endpoint as IPv4:port, [IPv6]:port, or FQDN:port (e.g. 10.0.30.11:5432 or dns1.internal:53)."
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
                                    "Relative connection/datagram load-balancing weight (default 1, e.g. 2)."
                                )
                                ui.number(
                                    "Max Conns",
                                    min=0,
                                    value=orig.get("max_conns", 0),
                                    on_change=lambda e, o=orig: (
                                        o.update({"max_conns": int(e.value or 0)}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("w-24").tooltip(
                                    "Maximum simultaneous connections to this stream origin (0 means unlimited, e.g. 200)."
                                )
                                ui.number(
                                    "Max Fails",
                                    min=0,
                                    value=orig.get("max_fails", 1),
                                    on_change=lambda e, o=orig: (
                                        o.update({"max_fails": int(e.value or 0)}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("w-24").tooltip(
                                    "Failed communication attempts within Fail Timeout before marking origin unavailable (0 disables check, e.g. 2)."
                                )
                                ui.input(
                                    "Fail Timeout",
                                    value=orig.get("fail_timeout", "10s"),
                                    on_change=lambda e, o=orig: (
                                        o.update({"fail_timeout": e.value}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("w-24").tooltip(
                                    "Time window for Max Fails and unavailability hold-down duration (e.g. 10s, 30s)."
                                )
                                ui.input(
                                    "Slow Start",
                                    value=orig.get("slow_start", "0"),
                                    on_change=lambda e, o=orig: (
                                        o.update({"slow_start": e.value}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("w-24").tooltip(
                                    "NGINX Plus gradual weight ramp-up window after origin recovery (e.g. 10s, or 0 to disable)."
                                )
                                ui.checkbox(
                                    "Backup",
                                    value=orig.get("backup", False),
                                    on_change=lambda e, o=orig: (
                                        o.update({"backup": bool(e.value)}),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Route traffic to this origin only when all primary origins are down.")
                                if len(up["origins"]) > 1:
                                    ui.button(
                                        icon="remove_circle_outline",
                                        on_click=lambda _, u=up, i=o_idx: (
                                            u["origins"].pop(i),
                                            _rebuild_form(),
                                            _refresh_preview(),
                                        ),
                                    ).props("flat dense round size=sm color=negative")

                        up_exp_key = id(up)
                        with ui.expansion(
                            "Load Balancing Algorithm / Upstream Snippet (optional)",
                            icon="code",
                            value=expansion_state.get(up_exp_key, False),
                            on_value_change=lambda e, k=up_exp_key: expansion_state.update({k: bool(e.value)}),
                        ).classes("w-full text-xs"):
                            up_snip_inner = ui.column().classes("w-full gap-2 pt-2")

                            def _render_up_snip(
                                u_obj: dict[str, Any] = up,
                                holder: Any = up_snip_inner,
                                exp_k: int = up_exp_key,
                            ) -> None:
                                holder.clear()
                                u_mode = u_obj.get("snippet_mode", "none")
                                with holder:
                                    ui.toggle(
                                        {
                                            "none": "Default (Round Robin)",
                                            "inline": "Inline Directives",
                                            "url": "Source of Truth URL",
                                        },
                                        value=u_mode,
                                        on_change=lambda e, u=u_obj, h=holder, k=exp_k: (
                                            u.update({"snippet_mode": e.value}),
                                            expansion_state.update({k: True}),
                                            _render_up_snip(u, h, k),
                                            _refresh_preview(),
                                        ),
                                    ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                                        "Inject custom NGINX stream upstream directives (such as least_conn; or hash $remote_addr consistent;) inline or via GitOps URL."
                                    )
                                    if u_mode == "inline":
                                        ui.textarea(
                                            "Stream Upstream Directives",
                                            placeholder="least_conn;\n# or: hash $remote_addr consistent;",
                                            value=u_obj.get("snippet_content", ""),
                                            on_change=lambda e, u=u_obj: (
                                                u.update({"snippet_content": e.value}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense rows=2").classes("w-full font-mono text-xs").tooltip(
                                            "Valid NGINX stream upstream directives (e.g. least_conn; or hash $remote_addr consistent;)."
                                        )
                                    elif u_mode == "url":
                                        with ui.row().classes("w-full gap-2 flex-wrap"):
                                            up_sauth_opts, up_sauth_val = build_uuid_select_options(
                                                server_auth_recs,
                                                u_obj.get("snippet_server_auth", ""),
                                                empty_label="(None - Public URL)",
                                            )
                                            u_obj["snippet_server_auth"] = up_sauth_val or ""
                                            ui.input(
                                                "Snippet Source of Truth URL *",
                                                placeholder="https://gitops.example.com/nginx/stream-upstream.conf",
                                                value=u_obj.get("snippet_url", ""),
                                                on_change=lambda e, u=u_obj: (
                                                    u.update({"snippet_url": e.value}),
                                                    _refresh_preview(),
                                                ),
                                            ).props("outlined dense").classes("flex-1").tooltip(
                                                "HTTP(S) URL serving raw NGINX stream upstream directives."
                                            )
                                            ui.select(
                                                options=up_sauth_opts,
                                                label="Upstream / SoT Auth Profile",
                                                value=up_sauth_val or "",
                                                on_change=lambda e, u=u_obj: (
                                                    u.update({"snippet_server_auth": e.value or ""}),
                                                    _refresh_preview(),
                                                ),
                                            ).props("outlined dense").classes("w-60").tooltip(
                                                "Optional Upstream/SoT authentication profile from Redis used to fetch the snippet URL."
                                            )

                            _render_up_snip()

            # 3. Stream TCP / UDP Listeners
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("2. Stream TCP / UDP Listeners").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    with ui.row().classes("items-center gap-2"):
                        ui.button(
                            "Add TCP Server",
                            icon="add",
                            on_click=lambda: (
                                state["layer4_servers"].append(
                                    {
                                        "name": f"tcp_srv_{len(state['layer4_servers']) + 1}",
                                        "resolver": "",
                                        "log_profile": "",
                                        "upstream": l4_pool_names[0] if l4_pool_names else "",
                                        "listen": {
                                            "address": "6379",
                                            "protocol": "tcp",
                                            "tls_enabled": False,
                                            "certificate": "",
                                            "key": "",
                                            "ciphers": "",
                                            "protocols": ["TLSv1.2", "TLSv1.3"],
                                            "mtls_profile": "",
                                        },
                                        "snippet_mode": "none",
                                        "snippet_content": "",
                                        "snippet_url": "",
                                        "snippet_server_auth": "",
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")
                        ui.button(
                            "Add UDP Server",
                            icon="add",
                            on_click=lambda: (
                                state["layer4_servers"].append(
                                    {
                                        "name": f"udp_srv_{len(state['layer4_servers']) + 1}",
                                        "resolver": "",
                                        "log_profile": "",
                                        "upstream": l4_pool_names[0] if l4_pool_names else "",
                                        "listen": {
                                            "address": "5353",
                                            "protocol": "udp",
                                            "tls_enabled": False,
                                            "certificate": "",
                                            "key": "",
                                            "ciphers": "",
                                            "protocols": ["TLSv1.2", "TLSv1.3"],
                                            "mtls_profile": "",
                                        },
                                        "snippet_mode": "none",
                                        "snippet_content": "proxy_responses 1;",
                                        "snippet_url": "",
                                        "snippet_server_auth": "",
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("unelevated dense no-caps size=sm color=primary")

                for s_idx, lsrv in enumerate(state["layer4_servers"]):
                    proto = (lsrv.get("listen") or {}).get("protocol", "tcp")
                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            with ui.row().classes("items-center gap-2"):
                                nd_badge(
                                    proto.upper(),
                                    variant="emerald" if proto == "tcp" else "amber",
                                    extra_classes="font-mono text-[10px]",
                                )
                                ui.label(f"Stream Listener #{s_idx + 1}").classes("text-xs font-bold uppercase nd-muted")
                            if len(state["layer4_servers"]) > 1:
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, i=s_idx: (
                                        state["layer4_servers"].pop(i),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("flat dense round size=sm color=negative")

                        with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                            ui.input(
                                "Server Name * (alphanumeric/_/-)",
                                value=lsrv["name"],
                                on_change=lambda e, s=lsrv: (s.update({"name": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("w-48").tooltip(
                                "Unique NGINX stream server identifier used for status_zone and config filename (e.g. postgres_tcp_listener)."
                            )
                            ui.select(
                                options={"tcp": "TCP (Connection-Oriented)", "udp": "UDP (Datagrams)"},
                                label="Transport Protocol *",
                                value=proto,
                                on_change=lambda e, s=lsrv: (
                                    s["listen"].update(
                                        {
                                            "protocol": e.value,
                                            "tls_enabled": False if e.value == "udp" else s["listen"].get("tls_enabled", False),
                                        }
                                    ),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-52").tooltip(
                                "Choose 'tcp' (databases, Redis, MQTT, LDAPS, custom TCP) or 'udp' (DNS, Syslog, RADIUS, QUIC/game traffic)."
                            )
                            ui.input(
                                "Listen Address:Port *",
                                placeholder="5432 or 0.0.0.0:5353",
                                value=lsrv["listen"]["address"],
                                on_change=lambda e, s=lsrv: (
                                    s["listen"].update({"address": e.value}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Port or IP:port bound by NGINX stream listener; port is required (e.g. 5432, 5353, 0.0.0.0:6379, [::]:5432)."
                            )
                            cur_up_val = str(lsrv.get("upstream") or "").strip()
                            up_sel = (
                                ui.select(
                                    options=_build_pool_options_for(cur_up_val),
                                    label="Target Stream Upstream *",
                                    value=cur_up_val,
                                    on_change=lambda e, s=lsrv: (s.update({"upstream": e.value or ""}), _refresh_preview()),
                                )
                                .props("outlined dense")
                                .classes("flex-1 min-w-[180px]")
                                .tooltip(
                                    "Stream Upstream Pool name receiving proxied TCP connections or UDP datagrams (e.g. postgres_tcp_pool)."
                                )
                            )
                            upstream_selects.append((lsrv, up_sel))

                        stream_sec_row = ui.row().classes("w-full items-center justify-between gap-3 flex-wrap")
                        stream_tls_holder = ui.column().classes("w-full")

                        def _render_stream_tls(s_obj: dict[str, Any] = lsrv, holder: Any = stream_tls_holder) -> None:
                            holder.clear()
                            if (s_obj.get("listen") or {}).get("protocol", "tcp") == "tcp" and s_obj["listen"].get("tls_enabled"):
                                with holder:
                                    render_tls_listener_fields(
                                        listen_dict=s_obj["listen"],
                                        cert_names=cert_recs,
                                        key_names=key_recs,
                                        mtls_names=mtls_auth_recs,
                                        on_change=_refresh_preview,
                                    )

                        with stream_sec_row:
                            lsrv_res_opts, lsrv_res_val = build_uuid_select_options(
                                resolver_recs, lsrv.get("resolver", ""), empty_label="(None)"
                            )
                            lsrv["resolver"] = lsrv_res_val or ""
                            lsrv_log_opts, lsrv_log_val = build_uuid_select_options(
                                stream_log_recs, lsrv.get("log_profile", ""), empty_label="(None)"
                            )
                            lsrv["log_profile"] = lsrv_log_val or ""
                            with ui.row().classes("items-center gap-3 flex-wrap"):
                                ui.select(
                                    options=lsrv_res_opts,
                                    label="DNS Resolver Profile (from Redis)",
                                    value=lsrv_res_val or "",
                                    on_change=lambda e, s=lsrv: (s.update({"resolver": e.value or ""}), _refresh_preview()),
                                ).props("outlined dense").classes("w-60").tooltip(
                                    "Optional DNS Resolver profile from Redis included in this stream server block."
                                )
                                ui.select(
                                    options=lsrv_log_opts,
                                    label="Stream Log Profile (from Redis)",
                                    value=lsrv_log_val or "",
                                    on_change=lambda e, s=lsrv: (s.update({"log_profile": e.value or ""}), _refresh_preview()),
                                ).props("outlined dense").classes("w-60").tooltip(
                                    "Optional Stream Log Profile from Redis configuring access_log and error_log (plus bundled custom log_format) for this TCP/UDP server."
                                )
                            if proto == "tcp":
                                ui.switch(
                                    "TLS Termination (SSL over TCP)",
                                    value=lsrv["listen"].get("tls_enabled", False),
                                    on_change=lambda e, s=lsrv, h=stream_tls_holder: (
                                        s["listen"].update({"tls_enabled": bool(e.value)}),
                                        _render_stream_tls(s, h),
                                        _refresh_preview(),
                                    ),
                                ).tooltip(
                                    "Terminate TLS on incoming TCP connections (`listen ... ssl;`) with Certificate, Key, TLS Protocols & Ciphers."
                                )
                            else:
                                ui.label("Note: TLS termination in NGINX stream listeners applies to TCP only.").classes(
                                    "text-xs nd-muted"
                                )

                        _render_stream_tls()

                        srv_exp_key = id(lsrv)
                        with ui.expansion(
                            "Stream Timeouts, UDP Responses & Custom Snippet (optional)",
                            icon="tune",
                            value=expansion_state.get(srv_exp_key, False),
                            on_value_change=lambda e, k=srv_exp_key: expansion_state.update({k: bool(e.value)}),
                        ).classes("w-full text-xs"):
                            srv_snip_inner = ui.column().classes("w-full gap-2 pt-2")

                            def _render_srv_snip(
                                s_obj: dict[str, Any] = lsrv,
                                holder: Any = srv_snip_inner,
                                exp_k: int = srv_exp_key,
                            ) -> None:
                                holder.clear()
                                s_mode = s_obj.get("snippet_mode", "none")
                                with holder:
                                    ui.toggle(
                                        {
                                            "none": "No Snippet",
                                            "inline": "Inline Stream Directives",
                                            "url": "Source of Truth URL",
                                        },
                                        value=s_mode,
                                        on_change=lambda e, s=s_obj, h=holder, k=exp_k: (
                                            s.update({"snippet_mode": e.value}),
                                            expansion_state.update({k: True}),
                                            _render_srv_snip(s, h, k),
                                            _refresh_preview(),
                                        ),
                                    ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                                        "Attach custom NGINX stream server directives (such as proxy_timeout, proxy_connect_timeout, or UDP proxy_responses) inline or via URL."
                                    )
                                    if s_mode == "inline":
                                        ui.textarea(
                                            "Stream Server Directives",
                                            placeholder="proxy_connect_timeout 5s;\nproxy_timeout 60s;\n# For UDP: proxy_responses 1;",
                                            value=s_obj.get("snippet_content", ""),
                                            on_change=lambda e, s=s_obj: (
                                                s.update({"snippet_content": e.value}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense rows=3").classes("w-full font-mono text-xs").tooltip(
                                            "NGINX stream server directives (e.g. proxy_connect_timeout 5s; proxy_timeout 60s; proxy_responses 1;)."
                                        )
                                    elif s_mode == "url":
                                        with ui.row().classes("w-full gap-2 flex-wrap"):
                                            srv_sauth_opts, srv_sauth_val = build_uuid_select_options(
                                                server_auth_recs,
                                                s_obj.get("snippet_server_auth", ""),
                                                empty_label="(None - Public URL)",
                                            )
                                            s_obj["snippet_server_auth"] = srv_sauth_val or ""
                                            ui.input(
                                                "Snippet Source of Truth URL *",
                                                placeholder="https://gitops.example.com/nginx/stream-server.conf",
                                                value=s_obj.get("snippet_url", ""),
                                                on_change=lambda e, s=s_obj: (
                                                    s.update({"snippet_url": e.value}),
                                                    _refresh_preview(),
                                                ),
                                            ).props("outlined dense").classes("flex-1").tooltip(
                                                "HTTP(S) URL serving raw NGINX stream server directives."
                                            )
                                            ui.select(
                                                options=srv_sauth_opts,
                                                label="Upstream / SoT Auth Profile",
                                                value=srv_sauth_val or "",
                                                on_change=lambda e, s=s_obj: (
                                                    s.update({"snippet_server_auth": e.value or ""}),
                                                    _refresh_preview(),
                                                ),
                                            ).props("outlined dense").classes("w-60").tooltip(
                                                "Optional Upstream/SoT authentication profile from Redis used to fetch the snippet URL."
                                            )

                            _render_srv_snip()

            # 4. Optional Stream Log Formats
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("3. Stream Log Formats (optional)").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    ui.button(
                        "Add Stream Log Format",
                        icon="add",
                        on_click=lambda: (
                            state.setdefault("logformats", []).append(
                                {
                                    "name": f"stream_fmt_{len(state.get('logformats') or []) + 1}",
                                    "escape": "default",
                                    "format": "$remote_addr [$time_local] $protocol $status $bytes_sent $bytes_received $session_time",
                                }
                            ),
                            _rebuild_form(),
                            _refresh_preview(),
                        ),
                    ).props("outline dense no-caps size=sm")

                if not state.get("logformats"):
                    ui.label("No custom stream log formats defined. Click 'Add Stream Log Format' if needed.").classes(
                        "text-xs nd-muted"
                    )
                for lf_idx, lf in enumerate(state.get("logformats") or []):
                    with ui.row().classes("w-full nd-subcard p-3 items-center gap-2 flex-wrap"):
                        ui.input(
                            "Format Name *",
                            value=lf["name"],
                            on_change=lambda e, item=lf: (item.update({"name": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("w-40").tooltip(
                            "Unique NGINX stream `log_format` identifier (e.g. stream_basic, stream_json)."
                        )
                        ui.select(
                            options=["default", "json", "none"],
                            label="Escape Mode",
                            value=lf.get("escape", "default"),
                            on_change=lambda e, item=lf: (item.update({"escape": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("w-32").tooltip(
                            "Character escaping applied to NGINX variables in logs: 'default', 'json', or 'none'."
                        )
                        ui.input(
                            "Log Format Pattern *",
                            value=lf["format"],
                            on_change=lambda e, item=lf: (item.update({"format": e.value}), _refresh_preview()),
                        ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                            "NGINX stream log_format string (e.g. $remote_addr [$time_local] $protocol $status $session_time)."
                        )
                        ui.button(
                            icon="delete_outline",
                            on_click=lambda _, i=lf_idx: (
                                state["logformats"].pop(i),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("flat dense round size=sm color=negative")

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
