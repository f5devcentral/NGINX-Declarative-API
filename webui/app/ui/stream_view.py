"""Stream (Layer 4 TCP & UDP) Use Case SPA builder for NGINX Declarative API v5.7."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import ui

from app.builder import build_stream_declaration
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    confirm_delete_dialog,
    copy_to_clipboard,
    format_ui_error,
    nd_badge,
    page_title_bar,
    select_opts_with_value,
)


def default_stream_state() -> dict[str, Any]:
    return {
        "deployment_id": "",
        "deployment_name": "TCP & UDP Stream Load Balancer",
        "deployment_description": "Layer 4 NGINX stream servers for TCP database/messaging and UDP DNS/telemetry workloads",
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
) -> None:
    """Render the dedicated Layer 4 Stream (TCP & UDP) visual builder."""
    state = default_stream_state()
    if initial_deployment and initial_deployment.get("use_case") == "stream":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            for k, v in saved_ui.items():
                state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    save_btn_ref: dict[str, Any] = {"btn": None}

    def _reset_new() -> None:
        state.clear()
        state.update(default_stream_state())
        if save_btn_ref["btn"] is not None:
            save_btn_ref["btn"].set_text("Save Deployment to Redis")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()

    def _load_saved_deployment(rec: dict[str, Any]) -> None:
        state.clear()
        state.update(default_stream_state())
        saved_ui = copy.deepcopy(rec.get("ui_state") or {})
        for k, v in saved_ui.items():
            state[k] = v
        state["deployment_id"] = rec["id"]
        state["deployment_name"] = rec.get("name", state["deployment_name"])
        state["deployment_description"] = rec.get("description", "")
        if save_btn_ref["btn"] is not None:
            save_btn_ref["btn"].set_text("Update Deployment")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()

    def _delete_saved_deployment(did: str) -> None:
        store.delete_deployment(did)
        if state.get("deployment_id") == did:
            state["deployment_id"] = ""
            if save_btn_ref["btn"] is not None:
                save_btn_ref["btn"].set_text("Save Deployment to Redis")
        ui.notify("Stream deployment deleted from Redis.", type="info")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()
        on_data_changed()

    def _save_deployment() -> None:
        if not str(state["deployment_name"]).strip():
            ui.notify("Deployment name is required.", type="negative")
            return
        try:
            compiled = build_stream_declaration(state, store)
            saved = store.save_deployment(
                name=state["deployment_name"],
                use_case="stream",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=state["deployment_id"] or None,
            )
            state["deployment_id"] = saved["id"]
            if save_btn_ref["btn"] is not None:
                save_btn_ref["btn"].set_text("Update Deployment")
            ui.notify(f"Stream deployment '{saved['name']}' saved to Redis (ID: {saved['id'][:8]}...)", type="positive")
            _rebuild_saved_list()
            _rebuild_form()
            _refresh_preview()
            on_data_changed()
            on_saved(saved["id"])
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _render_actions() -> None:
        ui.button("New Stream Deployment", icon="add", on_click=_reset_new).props("outline no-caps dense")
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
        title="Stream Servers Builder (TCP / UDP)",
        subtitle="Configure Layer 4 TCP & UDP listeners, upstream origin pools, TLS termination, dynamic DNS resolvers, and stream snippets.",
        icon="cable",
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
                items = store.list_deployments("stream")
            except Exception as exc:
                ui.label(f"Redis unavailable: {exc}").classes("text-xs text-red-400")
                return

            with ui.card().classes("nd-card w-full p-4 gap-2"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Saved in Redis ({len(items)})").classes("text-sm font-semibold")
                    ui.label("Stream TCP / UDP deployments persisted for REST declaration & full assembly").classes(
                        "text-xs nd-muted"
                    )

                if not items:
                    ui.label("No Stream (TCP / UDP) deployments stored in Redis yet.").classes("text-xs nd-muted py-2")
                else:
                    for item in items:
                        is_sel = item["id"] == state.get("deployment_id")
                        b_cls = "border-emerald-500/60" if is_sel else ""
                        ui_st = item.get("ui_state") or {}
                        srvs = ui_st.get("layer4_servers") or []
                        tcp_cnt = sum(1 for s in srvs if (s.get("listen") or {}).get("protocol", "tcp") == "tcp")
                        udp_cnt = sum(1 for s in srvs if (s.get("listen") or {}).get("protocol") == "udp")
                        badge_txt = f"stream · {tcp_cnt} TCP / {udp_cnt} UDP"
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3 py-2 gap-2 {b_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click", lambda _, r=item: _load_saved_deployment(r)
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(item["name"]).classes("text-sm font-semibold")
                                    nd_badge(badge_txt, variant="amber", extra_classes="text-[10px]")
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
                                        "Stream deployment",
                                        nm,
                                        lambda: _delete_saved_deployment(did),
                                    ),
                                ).props("flat dense round size=sm color=negative").tooltip("Delete from Redis")

    def _refresh_preview() -> None:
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
            client_auth_names = [
                p["name"] for p in all_auth if p.get("subtype") == "client" and (p.get("data") or {}).get("type") == "mtls"
            ]
            server_auth_names = [p["name"] for p in all_auth if p.get("subtype") == "server"]
            resolver_names = [p["name"] for p in store.list_profiles("resolvers")]
            all_certs = store.list_profiles("certificates")
            cert_names = [p["name"] for p in all_certs if p.get("subtype") == "certificate"]
            key_names = [p["name"] for p in all_certs if p.get("subtype") == "key"]
        except Exception:
            client_auth_names = server_auth_names = resolver_names = cert_names = key_names = []

        res_opts = {"": "(None)"} | {r: r for r in resolver_names}
        sauth_opts = {"": "(None - Public URL)"} | {a: a for a in server_auth_names}
        mtls_opts = {"": "(None)"} | {c: c for c in client_auth_names}
        l4_pool_names = [u.get("name", "") for u in state["layer4_upstreams"] if u.get("name")]

        with form_col:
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

            # 2. Stream Upstream Pools (.declaration.layer4.upstreams[])
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("1. Stream Upstream Pools (.declaration.layer4.upstreams[])").classes(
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
                            ui.select(
                                options=res_opts,
                                label="DNS Resolver Profile (from Redis)",
                                value=up.get("resolver", "") if up.get("resolver", "") in res_opts else "",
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

                        with ui.expansion("Load Balancing Algorithm / Upstream Snippet (optional)", icon="code").classes(
                            "w-full text-xs"
                        ):
                            with ui.column().classes("w-full gap-2 pt-2"):
                                u_mode = up.get("snippet_mode", "none")
                                ui.toggle(
                                    {
                                        "none": "Default (Round Robin)",
                                        "inline": "Inline Directives",
                                        "url": "Source of Truth URL",
                                    },
                                    value=u_mode,
                                    on_change=lambda e, u=up: (
                                        u.update({"snippet_mode": e.value}),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                                    "Inject custom NGINX stream upstream directives (such as least_conn; or hash $remote_addr consistent;) inline or via GitOps URL."
                                )
                                if u_mode == "inline":
                                    ui.textarea(
                                        "Stream Upstream Directives",
                                        placeholder="least_conn;\n# or: hash $remote_addr consistent;",
                                        value=up.get("snippet_content", ""),
                                        on_change=lambda e, u=up: (
                                            u.update({"snippet_content": e.value}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense rows=2").classes("w-full font-mono text-xs").tooltip(
                                        "Valid NGINX stream upstream directives (e.g. least_conn; or hash $remote_addr consistent;)."
                                    )
                                elif u_mode == "url":
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.input(
                                            "Snippet Source of Truth URL *",
                                            placeholder="https://gitops.example.com/nginx/stream-upstream.conf",
                                            value=up.get("snippet_url", ""),
                                            on_change=lambda e, u=up: (
                                                u.update({"snippet_url": e.value}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "HTTP(S) URL serving raw NGINX stream upstream directives."
                                        )
                                        ui.select(
                                            options=sauth_opts,
                                            label="Upstream / SoT Auth Profile",
                                            value=up.get("snippet_server_auth", "")
                                            if up.get("snippet_server_auth", "") in sauth_opts
                                            else "",
                                            on_change=lambda e, u=up: (
                                                u.update({"snippet_server_auth": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-60").tooltip(
                                            "Optional Upstream/SoT authentication profile from Redis used to fetch the snippet URL."
                                        )

            # 3. Stream TCP / UDP Listeners (.declaration.layer4.servers[])
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("2. Stream TCP / UDP Listeners (.declaration.layer4.servers[])").classes(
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

                        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                            ui.select(
                                options=res_opts,
                                label="DNS Resolver Profile (from Redis)",
                                value=lsrv.get("resolver", "") if lsrv.get("resolver", "") in res_opts else "",
                                on_change=lambda e, s=lsrv: (s.update({"resolver": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("w-64").tooltip(
                                "Optional DNS Resolver profile from Redis included in this stream server block."
                            )
                            if proto == "tcp":
                                ui.switch(
                                    "TLS Termination (SSL over TCP)",
                                    value=lsrv["listen"].get("tls_enabled", False),
                                    on_change=lambda e, s=lsrv: (
                                        s["listen"].update({"tls_enabled": bool(e.value)}),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).tooltip(
                                    "Terminate TLS on incoming TCP connections (`listen ... ssl;`) using a Certificate & Key from Profiles -> TLS."
                                )
                            else:
                                ui.label("Note: TLS termination in NGINX stream listeners applies to TCP only.").classes(
                                    "text-xs nd-muted"
                                )

                        if proto == "tcp" and lsrv["listen"].get("tls_enabled"):
                            c_opts, c_val = select_opts_with_value(cert_names, lsrv["listen"].get("certificate", ""))
                            k_opts, k_val = select_opts_with_value(key_names, lsrv["listen"].get("key", ""))
                            with ui.column().classes("w-full border border-slate-500/20 rounded-lg p-3 gap-2"):
                                with ui.row().classes("w-full gap-3 flex-wrap"):
                                    ui.select(
                                        options=c_opts,
                                        label="TLS Certificate Name *",
                                        value=c_val,
                                        new_value_mode="add-unique",
                                        on_change=lambda e, s=lsrv: (
                                            s["listen"].update({"certificate": e.value or ""}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                                        "TLS Certificate profile name configured under Profiles -> TLS (e.g. edge_tls_cert)."
                                    )
                                    ui.select(
                                        options=k_opts,
                                        label="TLS Private Key Name *",
                                        value=k_val,
                                        new_value_mode="add-unique",
                                        on_change=lambda e, s=lsrv: (
                                            s["listen"].update({"key": e.value or ""}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                                        "TLS Private Key profile name configured under Profiles -> TLS (e.g. edge_tls_key)."
                                    )
                                with ui.row().classes("w-full gap-3 flex-wrap"):
                                    ui.select(
                                        options=["TLSv1.2", "TLSv1.3"],
                                        label="Allowed TLS Protocols",
                                        multiple=True,
                                        value=lsrv["listen"].get("protocols") or ["TLSv1.2", "TLSv1.3"],
                                        on_change=lambda e, s=lsrv: (
                                            s["listen"].update({"protocols": list(e.value or [])}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense use-chips").classes("w-56").tooltip(
                                        "TLS protocol versions accepted by `ssl_protocols` on this TCP stream listener."
                                    )
                                    ui.input(
                                        "SSL Ciphers (optional)",
                                        placeholder="HIGH:!aNULL:!MD5",
                                        value=lsrv["listen"].get("ciphers", ""),
                                        on_change=lambda e, s=lsrv: (
                                            s["listen"].update({"ciphers": e.value}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                        "Optional OpenSSL cipher list string for `ssl_ciphers` (e.g. HIGH:!aNULL:!MD5)."
                                    )
                                    ui.select(
                                        options=mtls_opts,
                                        label="Client mTLS Profile (optional)",
                                        value=lsrv["listen"].get("mtls_profile", "")
                                        if lsrv["listen"].get("mtls_profile", "") in mtls_opts
                                        else "",
                                        on_change=lambda e, s=lsrv: (
                                            s["listen"].update({"mtls_profile": e.value or ""}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("w-56").tooltip(
                                        "Optional Client mTLS Authentication profile from Redis verifying client certificates on this TCP listener."
                                    )

                        with ui.expansion("Stream Timeouts, UDP Responses & Custom Snippet (optional)", icon="tune").classes(
                            "w-full text-xs"
                        ):
                            with ui.column().classes("w-full gap-2 pt-2"):
                                s_mode = lsrv.get("snippet_mode", "none")
                                ui.toggle(
                                    {
                                        "none": "No Snippet",
                                        "inline": "Inline Stream Directives",
                                        "url": "Source of Truth URL",
                                    },
                                    value=s_mode,
                                    on_change=lambda e, s=lsrv: (
                                        s.update({"snippet_mode": e.value}),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("dense no-caps unelevated toggle-color=primary").tooltip(
                                    "Attach custom NGINX stream server directives (such as proxy_timeout, proxy_connect_timeout, or UDP proxy_responses) inline or via URL."
                                )
                                if s_mode == "inline":
                                    ui.textarea(
                                        "Stream Server Directives",
                                        placeholder="proxy_connect_timeout 5s;\nproxy_timeout 60s;\n# For UDP: proxy_responses 1;",
                                        value=lsrv.get("snippet_content", ""),
                                        on_change=lambda e, s=lsrv: (
                                            s.update({"snippet_content": e.value}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense rows=3").classes("w-full font-mono text-xs").tooltip(
                                        "NGINX stream server directives (e.g. proxy_connect_timeout 5s; proxy_timeout 60s; proxy_responses 1;)."
                                    )
                                elif s_mode == "url":
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.input(
                                            "Snippet Source of Truth URL *",
                                            placeholder="https://gitops.example.com/nginx/stream-server.conf",
                                            value=lsrv.get("snippet_url", ""),
                                            on_change=lambda e, s=lsrv: (
                                                s.update({"snippet_url": e.value}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("flex-1").tooltip(
                                            "HTTP(S) URL serving raw NGINX stream server directives."
                                        )
                                        ui.select(
                                            options=sauth_opts,
                                            label="Upstream / SoT Auth Profile",
                                            value=lsrv.get("snippet_server_auth", "")
                                            if lsrv.get("snippet_server_auth", "") in sauth_opts
                                            else "",
                                            on_change=lambda e, s=lsrv: (
                                                s.update({"snippet_server_auth": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-60").tooltip(
                                            "Optional Upstream/SoT authentication profile from Redis used to fetch the snippet URL."
                                        )

            # 4. Optional Stream Log Formats (.declaration.layer4.logformats[])
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("3. Stream Log Formats (.declaration.layer4.logformats[] · optional)").classes(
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

    _rebuild_saved_list()
    _rebuild_form()
    _refresh_preview()
