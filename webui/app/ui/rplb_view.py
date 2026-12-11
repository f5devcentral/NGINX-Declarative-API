"""Reverse Proxy & Load Balancer Use Case SPA builder (L7 HTTP/HTTPS & L4 TCP/UDP Stream)."""

from __future__ import annotations

import copy
from typing import Any, Callable

from nicegui import ui

from app.builder import build_reverse_proxy_declaration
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


def default_rplb_state() -> dict[str, Any]:
    return {
        "deployment_id": "",
        "deployment_name": "Web App Reverse Proxy & Load Balancer",
        "deployment_description": "HTTP L7 load-balanced upstream pool with health checks and sticky sessions",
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
                "log": {
                    "access_destination": "",
                    "access_format": "combined",
                    "error_destination": "",
                    "error_level": "info",
                },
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
                        "waf": {
                            "enabled": False,
                            "policy": "",
                        },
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
        "layer4_upstreams": [],
        "layer4_servers": [],
    }


def render_rplb_view(
    store: RedisStore,
    initial_deployment: dict[str, Any] | None,
    on_saved: Callable[[str], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
) -> None:
    """Render the Reverse Proxy / Load Balancer (HTTP L7 & Stream L4) builder."""
    state = default_rplb_state()
    if initial_deployment and initial_deployment.get("use_case") == "reverse_proxy":
        saved_ui = copy.deepcopy(initial_deployment.get("ui_state") or {})
        if saved_ui:
            for k, v in saved_ui.items():
                state[k] = v
        state["deployment_id"] = initial_deployment["id"]
        state["deployment_name"] = initial_deployment.get("name", state["deployment_name"])
        state["deployment_description"] = initial_deployment.get("description", "")

    active_layer = {"tab": "l7"}
    save_btn_ref: dict[str, Any] = {"btn": None}

    def _reset_new() -> None:
        state.clear()
        state.update(default_rplb_state())
        if save_btn_ref["btn"] is not None:
            save_btn_ref["btn"].set_text("Save Deployment to Redis")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()

    def _load_saved_deployment(rec: dict[str, Any]) -> None:
        state.clear()
        state.update(default_rplb_state())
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
        ui.notify("Reverse Proxy / LB deployment deleted from Redis.", type="info")
        _rebuild_saved_list()
        _rebuild_form()
        _refresh_preview()
        on_data_changed()

    def _save_deployment() -> None:
        if not str(state["deployment_name"]).strip():
            ui.notify("Deployment name is required.", type="negative")
            return
        try:
            compiled = build_reverse_proxy_declaration(state, store)
            saved = store.save_deployment(
                name=state["deployment_name"],
                use_case="reverse_proxy",
                declaration=compiled,
                ui_state=copy.deepcopy(state),
                description=state["deployment_description"],
                deployment_id=state["deployment_id"] or None,
            )
            state["deployment_id"] = saved["id"]
            if save_btn_ref["btn"] is not None:
                save_btn_ref["btn"].set_text("Update Deployment")
            ui.notify(f"Reverse Proxy / LB '{saved['name']}' saved to Redis (ID: {saved['id'][:8]}...)", type="positive")
            _rebuild_saved_list()
            _rebuild_form()
            _refresh_preview()
            on_data_changed()
            on_saved(saved["id"])
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _render_actions() -> None:
        ui.button("New LB / Proxy", icon="add", on_click=_reset_new).props("outline no-caps dense")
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
        title="Reverse Proxy & Load Balancer Builder",
        subtitle="Configure L7 HTTP/HTTPS virtual servers, origin pools, stickiness, health checks, headers, and L4 TCP/UDP streams.",
        icon="alt_route",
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
                items = store.list_deployments("reverse_proxy")
            except Exception as exc:
                ui.label(f"Redis unavailable: {exc}").classes("text-xs text-red-400")
                return

            with ui.card().classes("nd-card w-full p-4 gap-2"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Saved in Redis ({len(items)})").classes("text-sm font-semibold")
                    ui.label("Reverse Proxy / LB deployments persisted for REST declaration & full assembly").classes(
                        "text-xs nd-muted"
                    )

                if not items:
                    ui.label("No Reverse Proxy / LB deployments stored in Redis yet.").classes("text-xs nd-muted py-2")
                else:
                    for item in items:
                        is_sel = item["id"] == state.get("deployment_id")
                        b_cls = "border-emerald-500/60" if is_sel else ""
                        ui_st = item.get("ui_state") or {}
                        l7_cnt = len(ui_st.get("http_servers") or [])
                        l4_cnt = len(ui_st.get("layer4_servers") or [])
                        badge_txt = f"reverse_proxy · {l7_cnt} L7 / {l4_cnt} L4"
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3 py-2 gap-2 {b_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click", lambda _, r=item: _load_saved_deployment(r)
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(item["name"]).classes("text-sm font-semibold")
                                    nd_badge(badge_txt, variant="sky", extra_classes="text-[10px]")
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
                                        "Reverse Proxy / LB deployment",
                                        nm,
                                        lambda: _delete_saved_deployment(did),
                                    ),
                                ).props("flat dense round size=sm color=negative").tooltip("Delete from Redis")

    def _refresh_preview() -> None:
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
            client_auth_names = [p["name"] for p in all_auth if p.get("subtype") == "client"]
            server_auth_names = [p["name"] for p in all_auth if p.get("subtype") == "server"]
            authz_names = [p["name"] for p in store.list_profiles("authorization")]
            rl_names = [p["name"] for p in store.list_profiles("rate_limit")]
            resolver_names = [p["name"] for p in store.list_profiles("resolvers")]
            all_waf = store.list_profiles("waf")
            waf_policy_names = [p["name"] for p in all_waf if p.get("subtype") == "policy"]
            all_certs = store.list_profiles("certificates")
            cert_names = [p["name"] for p in all_certs if p.get("subtype") == "certificate"]
            key_names = [p["name"] for p in all_certs if p.get("subtype") == "key"]
            cache_names = [p["name"] for p in store.list_profiles("cache")]
        except Exception:
            client_auth_names = server_auth_names = authz_names = rl_names = []
            resolver_names = waf_policy_names = cert_names = key_names = cache_names = []

        res_opts = {"": "(None)"} | {r: r for r in resolver_names}
        http_pool_names = [u.get("name", "") for u in state["http_upstreams"] if u.get("name")]
        upstream_url_opts = (
            [f"http://{n}" for n in http_pool_names] + [f"https://{n}" for n in http_pool_names]
        )

        with form_col:
            # Metadata Bar
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Deployment Metadata & Traffic Layer").classes(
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

                ui.toggle(
                    {
                        "l7": f"Layer 7 HTTP / HTTPS ({len(state['http_servers'])} Servers · {len(state['http_upstreams'])} Upstreams)",
                        "l4": f"Layer 4 TCP / UDP Stream ({len(state['layer4_servers'])} Servers · {len(state['layer4_upstreams'])} Upstreams)",
                    },
                    value=active_layer["tab"],
                    on_change=lambda e: (active_layer.update({"tab": e.value}), _rebuild_form()),
                ).props("no-caps unelevated toggle-color=primary").tooltip(
                    "Switch between Layer 7 HTTP/HTTPS reverse proxying (.declaration.http) and Layer 4 TCP/UDP streams (.declaration.layer4)."
                )

            if active_layer["tab"] == "l7":
                # ---------------- HTTP UPSTREAMS ----------------
                with ui.card().classes("nd-card w-full p-5 gap-3"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("1. HTTP Upstream Pools (.declaration.http.upstreams[])").classes(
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
                                ui.select(
                                    options=res_opts,
                                    label="DNS Resolver Profile (Redis)",
                                    value=up.get("resolver", "") if up.get("resolver", "") in res_opts else "",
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
                                ui.select(
                                    options=res_opts,
                                    label="DNS Resolver",
                                    value=srv.get("resolver", "") if srv.get("resolver", "") in res_opts else "",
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
                            with ui.row().classes("w-full items-center gap-3 flex-wrap"):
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
                                    on_change=lambda e, s=srv: (
                                        s["listen"].update({"tls_enabled": bool(e.value)}),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).tooltip("Enable HTTPS TLS termination using a Certificate & Private Key profile from Redis.")
                                waf_opts = {"": "(Disabled)"} | {w: w for w in waf_policy_names}
                                ui.select(
                                    options=waf_opts,
                                    label="Server WAF Policy (Redis)",
                                    value=srv["waf"]["policy"] if srv["waf"].get("enabled") and srv["waf"]["policy"] in waf_opts else "",
                                    on_change=lambda e, s=srv: (
                                        s["waf"].update({"enabled": bool(e.value), "policy": e.value or ""}),
                                        _refresh_preview(),
                                    ),
                                ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                                    "Optional server-wide F5 WAF Policy from Redis protecting all locations in this server."
                                )

                            if srv["listen"]["tls_enabled"]:
                                sc_opts, sc_val = select_opts_with_value(cert_names, srv["listen"].get("certificate", ""))
                                sk_opts, sk_val = select_opts_with_value(key_names, srv["listen"].get("key", ""))
                                with ui.row().classes("w-full gap-3"):
                                    ui.select(
                                        options=sc_opts,
                                        label="TLS Certificate Name *",
                                        value=sc_val,
                                        new_value_mode="add-unique",
                                        on_change=lambda e, s=srv: (
                                            s["listen"].update({"certificate": e.value or ""}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("flex-1").tooltip(
                                        "TLS Certificate profile name from Profiles -> TLS (e.g. edge_tls_cert)."
                                    )
                                    ui.select(
                                        options=sk_opts,
                                        label="TLS Private Key Name *",
                                        value=sk_val,
                                        new_value_mode="add-unique",
                                        on_change=lambda e, s=srv: (
                                            s["listen"].update({"key": e.value or ""}),
                                            _refresh_preview(),
                                        ),
                                    ).props("outlined dense").classes("flex-1").tooltip(
                                        "TLS Private Key profile name from Profiles -> TLS (e.g. edge_tls_key)."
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
                                                "waf": {"enabled": False, "policy": ""},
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

                                    # Attach Redis Profiles per Location
                                    rl_opts = {"": "(None)"} | {n: n for n in rl_names}
                                    az_opts = {"": "(None)"} | {n: n for n in authz_names}
                                    sa_opts = {"": "(None)"} | {n: n for n in server_auth_names}
                                    wf_opts = {"": "(None)"} | {n: n for n in waf_policy_names}
                                    ca_opts = {"": "(None)"} | {n: n for n in cache_names}
                                    with ui.row().classes("w-full gap-2 flex-wrap"):
                                        ui.select(
                                            options=client_auth_names,
                                            label="Client Auth (Redis)",
                                            multiple=True,
                                            value=[p for p in loc.get("client_auth_profiles", []) if p in client_auth_names],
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
                                            value=loc.get("authorization_profile", "") if loc.get("authorization_profile", "") in az_opts else "",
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
                                            value=loc.get("rate_limit_profile", "") if loc.get("rate_limit_profile", "") in rl_opts else "",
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
                                            value=(
                                                loc["waf"].get("policy", "")
                                                if loc.get("waf", {}).get("enabled") and loc["waf"].get("policy", "") in wf_opts
                                                else ""
                                            ),
                                            on_change=lambda e, lc=loc: (
                                                lc["waf"].update({"enabled": bool(e.value), "policy": e.value or ""}),
                                                _refresh_preview(),
                                            ),
                                        ).props("outlined dense").classes("w-44").tooltip(
                                            "Optional location-specific F5 WAF Policy overriding or supplementing the server WAF policy."
                                        )

                                    with ui.expansion("Active Health Check, Upstream Auth, Cache & HTTP Headers", icon="settings_ethernet").classes("w-full text-xs"):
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
                                                    value=loc.get("server_auth_profile", "") if loc.get("server_auth_profile", "") in sa_opts else "",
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
                                                    value=loc.get("cache_profile", "") if loc.get("cache_profile", "") in ca_opts else "",
                                                    on_change=lambda e, lc=loc: (
                                                        lc.update({"cache_profile": e.value or ""}),
                                                        _refresh_preview(),
                                                    ),
                                                ).props("outlined dense").classes("w-40").tooltip(
                                                    "Optional Cache Profile from Redis enabling proxy_cache on this location (e.g. edge_response_cache)."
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
                                                ui.label("Request Headers (to_server.set)").classes("text-xs font-semibold")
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
                                                ui.label("Response Headers (to_client.add)").classes("text-xs font-semibold")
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
            else:
                # ---------------- LAYER 4 TCP / UDP STREAM ----------------
                l4_pool_names = [u.get("name", "") for u in state["layer4_upstreams"] if u.get("name")]
                with ui.card().classes("nd-card w-full p-5 gap-3"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("1. Layer 4 Stream Upstreams (.declaration.layer4.upstreams[])").classes(
                            "text-sm font-bold uppercase tracking-wider text-emerald-500"
                        )
                        ui.button(
                            "Add L4 Upstream",
                            icon="add",
                            on_click=lambda: (
                                state["layer4_upstreams"].append(
                                    {
                                        "name": f"tcp_pool_{len(state['layer4_upstreams']) + 1}",
                                        "resolver": "",
                                        "origins": [
                                            {
                                                "server": "10.0.30.10:5432",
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

                    if not state["layer4_upstreams"]:
                        ui.label("No Layer 4 upstreams configured. Click 'Add L4 Upstream' to load-balance TCP/UDP backends.").classes(
                            "text-xs nd-muted"
                        )
                    for u_idx, up in enumerate(state["layer4_upstreams"]):
                        with ui.column().classes("w-full nd-subcard p-4 gap-2"):
                            with ui.row().classes("w-full items-center gap-2"):
                                ui.input(
                                    "L4 Upstream Name *",
                                    value=up["name"],
                                    on_change=lambda e, u=up: (u.update({"name": e.value}), _refresh_preview()),
                                ).props("outlined dense").classes("flex-1").tooltip(
                                    "Unique NGINX stream upstream pool identifier referenced by Layer 4 listeners (e.g. tcp_pool_1, pg_cluster)."
                                )
                                ui.select(
                                    options=res_opts,
                                    label="DNS Resolver (Redis)",
                                    value=up.get("resolver", "") if up.get("resolver", "") in res_opts else "",
                                    on_change=lambda e, u=up: (u.update({"resolver": e.value or ""}), _refresh_preview()),
                                ).props("outlined dense").classes("w-56").tooltip(
                                    "Optional DNS Resolver profile from Redis for resolving FQDN stream origins."
                                )
                                ui.button(
                                    "Add Origin",
                                    icon="add",
                                    on_click=lambda _, u=up: (
                                        u["origins"].append(
                                            {"server": "10.0.30.11:5432", "weight": 1, "max_fails": 1, "fail_timeout": "10s", "max_conns": 0, "slow_start": "0", "backup": False}
                                        ),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("flat dense no-caps size=sm color=primary")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, i=u_idx: (
                                        state["layer4_upstreams"].pop(i),
                                        _rebuild_form(),
                                        _refresh_preview(),
                                    ),
                                ).props("flat dense round color=negative")

                            for o_idx, orig in enumerate(up["origins"]):
                                with ui.row().classes("w-full items-center gap-2"):
                                    ui.input(
                                        "Origin host:port *",
                                        value=orig["server"],
                                        on_change=lambda e, o=orig: (o.update({"server": e.value}), _refresh_preview()),
                                    ).props("outlined dense").classes("flex-1").tooltip(
                                        "Backend TCP/UDP server IP:port or FQDN:port (e.g. 10.0.30.10:5432 or db-primary.internal:5432)."
                                    )
                                    ui.number(
                                        "Weight",
                                        min=1,
                                        value=orig["weight"],
                                        on_change=lambda e, o=orig: (o.update({"weight": int(e.value or 1)}), _refresh_preview()),
                                    ).props("outlined dense").classes("w-24").tooltip(
                                        "Relative connection load-balancing weight (default 1, e.g. 2)."
                                    )
                                    ui.checkbox(
                                        "Backup",
                                        value=orig["backup"],
                                        on_change=lambda e, o=orig: (o.update({"backup": bool(e.value)}), _refresh_preview()),
                                    ).tooltip("Mark origin as standby backup used only when primary origins are down.")
                                    if len(up["origins"]) > 1:
                                        ui.button(
                                            icon="close",
                                            on_click=lambda _, u=up, i=o_idx: (
                                                u["origins"].pop(i),
                                                _rebuild_form(),
                                                _refresh_preview(),
                                            ),
                                        ).props("flat dense round size=sm color=negative")

                with ui.card().classes("nd-card w-full p-5 gap-3"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("2. Layer 4 TCP / UDP Stream Listeners (.declaration.layer4.servers[])").classes(
                            "text-sm font-bold uppercase tracking-wider text-emerald-500"
                        )
                        ui.button(
                            "Add L4 Server",
                            icon="add",
                            on_click=lambda: (
                                state["layer4_servers"].append(
                                    {
                                        "name": f"l4_srv_{len(state['layer4_servers']) + 1}",
                                        "resolver": "",
                                        "upstream": l4_pool_names[0] if l4_pool_names else "",
                                        "listen": {"address": "5432", "protocol": "tcp", "tls_enabled": False, "certificate": "", "key": ""},
                                    }
                                ),
                                _rebuild_form(),
                                _refresh_preview(),
                            ),
                        ).props("outline dense no-caps size=sm")

                    for s_idx, lsrv in enumerate(state["layer4_servers"]):
                        with ui.row().classes("w-full nd-subcard p-4 items-center gap-2 flex-wrap"):
                            ui.input(
                                "Server Name *",
                                value=lsrv["name"],
                                on_change=lambda e, s=lsrv: (s.update({"name": e.value}), _refresh_preview()),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Unique Layer 4 stream server identifier (e.g. l4_srv_1, pg_listener)."
                            )
                            ui.input(
                                "Listen Address:Port *",
                                placeholder="5432 or 0.0.0.0:5432",
                                value=lsrv["listen"]["address"],
                                on_change=lambda e, s=lsrv: (
                                    s["listen"].update({"address": e.value}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-44").tooltip(
                                "Port or IP:port bound by the stream listener; port is mandatory for Layer 4 (e.g. 5432 or 0.0.0.0:5353)."
                            )
                            ui.select(
                                options=["tcp", "udp"],
                                label="Protocol",
                                value=lsrv["listen"]["protocol"],
                                on_change=lambda e, s=lsrv: (
                                    s["listen"].update({"protocol": e.value}),
                                    _refresh_preview(),
                                ),
                            ).props("outlined dense").classes("w-28").tooltip(
                                "Transport-layer protocol handled by this stream listener: 'tcp' or 'udp'."
                            )
                            l4_opts, l4_val = select_opts_with_value(l4_pool_names, lsrv.get("upstream", ""))
                            ui.select(
                                options=l4_opts,
                                label="Target L4 Upstream *",
                                value=l4_val,
                                new_value_mode="add-unique",
                                on_change=lambda e, s=lsrv: (s.update({"upstream": e.value or ""}), _refresh_preview()),
                            ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                "Name of a Layer 4 Upstream Pool defined above (without http:// prefix, e.g. tcp_pool_1)."
                            )
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, i=s_idx: (
                                    state["layer4_servers"].pop(i),
                                    _rebuild_form(),
                                    _refresh_preview(),
                                ),
                            ).props("flat dense round color=negative")

    _rebuild_saved_list()
    _rebuild_form()
    _refresh_preview()
