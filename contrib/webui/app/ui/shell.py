"""Single-Page Application shell: Top Status Bar, Left Navigation Sidebar, Dark/Light Theme, and Workspace."""

from __future__ import annotations

from typing import Any

from nicegui import app as nicegui_app
from nicegui import ui

from app.store import RedisStore
from app.ui.apigw_view import render_apigw_view
from app.ui.deployments_view import render_deployments_view
from app.ui.github_view import render_github_view
from app.ui.licenses_view import render_licenses_view
from app.ui.output_view import render_output_profiles_view
from app.ui.profiles_view import render_profiles_view
from app.ui.rplb_view import render_rplb_view
from app.ui.stream_view import render_stream_view
from app.ui.theme import GITHUB_OCTOCAT_SVG, cm_theme, inject_theme, nd_badge, set_nd_badge_variant

NAV_GROUPS: list[tuple[str, str, list[dict[str, str]]]] = [
    (
        "Output",
        "Control-plane destination profiles defining where NGINX configurations are published.",
        [
            {
                "key": "outputs",
                "label": "Output Profiles",
                "icon": "cloud_upload",
                "tooltip": "Configure NGINX Instance Manager and NGINX One Console targets, credentials, modules, and GitOps sync intervals.",
            },
        ],
    ),
    (
        "NGINX Licenses",
        "NGINX Plus R33+ subscription licenses and usage reporting stored strictly in local Redis (never pushed to GitHub).",
        [
            {
                "key": "licenses",
                "label": "NGINX Licenses",
                "icon": "workspace_premium",
                "tooltip": "Manage NGINX Plus JWT license tokens and usage reporting settings in local Redis — never synchronized to GitHub.",
            },
        ],
    ),
    (
        "Profiles",
        "Reusable security, traffic management, TLS, caching, and logging building blocks stored in Redis.",
        [
            {
                "key": "prof_authentication",
                "label": "Authentication",
                "icon": "verified_user",
                "tooltip": "Manage reusable client authentication (JWT, mTLS, OIDC) and upstream or Source-of-Truth credential profiles.",
            },
            {
                "key": "prof_authorization",
                "label": "Authorization",
                "icon": "admin_panel_settings",
                "tooltip": "Manage reusable JWT claim validation and RBAC authorization profiles (e.g. roles, scopes, HTTP 401/403).",
            },
            {
                "key": "prof_cache",
                "label": "Cache Profiles",
                "icon": "cached",
                "tooltip": "Manage reusable NGINX HTTP response cache zones attachable to API Gateways, virtual servers, and locations.",
            },
            {
                "key": "prof_resolvers",
                "label": "DNS Resolvers",
                "icon": "dns",
                "tooltip": "Manage reusable dynamic DNS resolver profiles for HTTP servers, API Gateways, upstreams, and stream listeners.",
            },
            {
                "key": "prof_logging",
                "label": "Log Profiles",
                "icon": "subject",
                "tooltip": "Manage reusable access and error logging profiles (with optional custom log_format) for HTTP and Stream TCP/UDP servers.",
            },
            {
                "key": "prof_njs",
                "label": "NGINX JavaScript",
                "icon": "code",
                "tooltip": "Manage reusable NGINX JavaScript (njs) ES modules from inline code or Source-of-Truth URLs for HTTP, Server, and Location hooks.",
            },
            {
                "key": "prof_rate_limit",
                "label": "Rate Limiting",
                "icon": "speed",
                "tooltip": "Manage reusable NGINX request rate-limiting shared memory zones (e.g. 100r/s per client IP or API key).",
            },
            {
                "key": "prof_certificates",
                "label": "TLS",
                "icon": "lock",
                "tooltip": "Manage reusable X.509 certificates, CA bundles, and private keys from pasted PEM or Source-of-Truth URLs.",
            },
            {
                "key": "prof_waf",
                "label": "WAF Policies",
                "icon": "shield",
                "tooltip": "Manage reusable F5 App Protect WAF security policies and WAF event log profiles from inline JSON or Source-of-Truth URLs.",
            },
        ],
    ),
    (
        "Deployments",
        "Application delivery and API Gateway declaration builders persisted in Redis.",
        [
            {
                "key": "apigw",
                "label": "API Gateway",
                "icon": "hub",
                "tooltip": "Build OpenAPI 2.0–3.2 API Gateway deployments with v5.7 contract enforcement, developer portals, and Redis profiles.",
            },
            {
                "key": "rplb",
                "label": "Reverse Proxy / LB",
                "icon": "alt_route",
                "tooltip": "Build Layer 7 HTTP/HTTPS reverse proxy and load balancer deployments with origin pools, health checks, and routing rules.",
            },
            {
                "key": "stream",
                "label": "Stream (TCP / UDP)",
                "icon": "cable",
                "tooltip": "Build Layer 4 TCP and UDP stream load balancer deployments with upstream pools, SSL over TCP, and stream logging.",
            },
        ],
    ),
    (
        "Composer",
        "Assemble full NGINX Declarative API v5.7 payloads from saved Output Profiles and Deployments.",
        [
            {
                "key": "deployments",
                "label": "Saved & Full Composer",
                "icon": "rocket_launch",
                "tooltip": "Combine a saved Output Profile and Deployment into a complete v5.7 JSON payload ready for the Declarative API.",
            },
        ],
    ),
    (
        "Source of Truth",
        "Synchronize Output Profiles, Profiles, Deployments, and Full Composers with remote GitHub repositories.",
        [
            {
                "key": "sot_github",
                "label": "GitHub",
                "icon": "",
                "tooltip": "Create and manage GitHub repository profiles (Organization, Repository, PAT) to pull, resync, commit, and push configurations.",
            },
        ],
    ),
]


def mount_spa_page(store: RedisStore) -> None:
    """Register the root ``/`` Single-Page Application route on NiceGUI."""

    @ui.page("/")
    def index_page() -> None:
        inject_theme()

        # Persist dark/light preference in per-user storage
        user_store = nicegui_app.storage.user
        initial_dark = bool(user_store.get("dark_mode", store.settings.default_dark_mode))
        dark_ctrl = ui.dark_mode(value=initial_dark)

        session_state: dict[str, Any] = {
            "section": "outputs",
            "dark": initial_dark,
            "sidebars_open": True,
            "editing_deployment": None,
            "last_saved_deployment_id": "",
            "auto_open_github_commit": False,
        }
        active_editors: list[Any] = []
        nav_buttons: dict[str, ui.button] = {}
        nav_badges: dict[str, ui.badge] = {}
        nav_invalid_badges: dict[str, ui.badge] = {}
        nav_updated_badges: dict[str, ui.badge] = {}
        tls_nav_icons: dict[str, Any] = {"expired": None, "expiring": None}
        license_nav_icons: dict[str, Any] = {"expired": None, "expiring": None}

        def _register_editor(ed: Any) -> None:
            active_editors.append(ed)

        def _is_dark() -> bool:
            return bool(session_state["dark"])

        def _toggle_theme() -> None:
            new_val = not session_state["dark"]
            session_state["dark"] = new_val
            user_store["dark_mode"] = new_val
            dark_ctrl.set_value(new_val)
            theme_btn.props(f"icon={'light_mode' if new_val else 'dark_mode'}")
            theme_btn.set_text("Light" if new_val else "Dark")
            target_cm_theme = cm_theme(new_val)
            for ed in list(active_editors):
                try:
                    ed.theme = target_cm_theme
                except Exception:
                    pass

        def _toggle_sidebars() -> None:
            new_open = not bool(session_state["sidebars_open"])
            session_state["sidebars_open"] = new_open
            left_drawer.set_value(new_open)
            saved_sidebar.set_visibility(new_open)
            if new_open:
                workspace_splitter.classes(remove="nd-saved-collapsed")
            else:
                workspace_splitter.classes(add="nd-saved-collapsed")

        # ---------------- TOP STATUS BAR ----------------
        with ui.header(elevated=False).classes("nd-header h-14 px-4 flex items-center justify-between gap-4"):
            with ui.row().classes("items-center gap-2.5 no-wrap"):
                ui.button(icon="menu", on_click=_toggle_sidebars).props("flat dense round size=sm").tooltip(
                    "Show or hide the left menu and Available Entries column"
                )
                with ui.element("div").classes(
                    "w-8 h-8 rounded-lg bg-emerald-500 flex items-center justify-center text-white font-bold text-sm shadow-sm"
                ):
                    ui.label("N")
                with ui.column().classes("gap-0"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.label("NGINX Declarative Studio").classes("text-sm font-bold tracking-tight")
                        nd_badge("v5.7", variant="emerald", extra_classes="text-[10px] font-mono")
                    ui.label("Single-Page Configuration & API Composer").classes("text-[10px] nd-muted max-sm:hidden")

            # Live Summary Status Pills
            status_bar_row = ui.row().classes("items-center gap-2 flex-wrap justify-end")

            with ui.row().classes("items-center gap-1.5 no-wrap"):
                ui.button(
                    "REST Docs",
                    icon="api",
                    on_click=lambda: ui.navigate.to("/docs", new_tab=True),
                ).props("outline dense no-caps size=sm").classes("px-2")

                theme_btn = ui.button(
                    "Light" if initial_dark else "Dark",
                    icon="light_mode" if initial_dark else "dark_mode",
                    on_click=_toggle_theme,
                ).props("outline dense no-caps size=sm").classes("px-2").tooltip("Switch Dark / Light theme")

        def _refresh_status_bar() -> None:
            info = store.summary()
            counts = info["counts"]
            status_bar_row.clear()
            with status_bar_row:
                # Redis connection pill
                with ui.element("div").classes("nd-status-pill cursor-pointer").on("click", _refresh_status_bar):
                    dot_cls = "bg-emerald-500" if info["redis_connected"] else "bg-red-500"
                    ui.element("span").classes(f"w-2 h-2 rounded-full {dot_cls}")
                    if info["redis_connected"]:
                        ui.label(f"Redis {info['redis_target']} ({info['redis_latency_ms']}ms)").classes("font-mono text-[11px]")
                    else:
                        ui.label("Redis Offline").classes("text-red-400 font-semibold text-[11px]")

                with ui.element("div").classes("nd-status-pill max-lg:hidden"):
                    ui.icon("cloud_upload", size="14px").classes("text-emerald-500")
                    ui.label(f"Outputs: {counts['outputs']}").classes("text-[11px]")

                with ui.element("div").classes("nd-status-pill max-lg:hidden"):
                    ui.icon("workspace_premium", size="14px").classes("text-emerald-500")
                    ui.label(f"Licenses: {counts.get('licenses', 0)}").classes("text-[11px]")

                with ui.element("div").classes("nd-status-pill max-lg:hidden"):
                    ui.icon("tune", size="14px").classes("text-sky-500")
                    ui.label(f"Profiles: {counts['profiles_total']}").classes("text-[11px]")

                with ui.element("div").classes("nd-status-pill"):
                    ui.icon("layers", size="14px").classes("text-emerald-500")
                    ui.label(
                        f"Deployments: {counts['deployments_total']} "
                        f"({counts['deployments_api_gateway']} AGW · "
                        f"{counts['deployments_reverse_proxy']} LB · "
                        f"{counts.get('deployments_stream', 0)} Stream)"
                    ).classes("text-[11px]")

                if info.get("github_enabled"):
                    gh_en_cnt = int(counts.get("github_profiles_enabled", 0))
                    upd_tot = int(counts.get("git_updated_total", 0))
                    with ui.element("div").classes("nd-status-pill cursor-pointer nd-github-status-pill").on(
                        "click", lambda: _navigate("sot_github")
                    ):
                        ui.html(GITHUB_OCTOCAT_SVG, sanitize=False).classes(
                            "inline-flex items-center " + ("text-indigo-500" if upd_tot > 0 else "text-emerald-500")
                        )
                        ui.label(f"GitHub: {gh_en_cnt} repo(s)").classes("text-[11px]")

                    if upd_tot > 0:
                        with ui.button(
                            f"Local changes ready to commit ({upd_tot})",
                            on_click=lambda: _open_github_commit_ready(),
                        ).props("unelevated dense no-caps size=sm").classes(
                            "nd-github-commit-reminder-btn"
                        ).tooltip(
                            "Local changes in Redis are ready to be committed and pushed to GitHub — click to review and commit."
                        ):
                            ui.html(GITHUB_OCTOCAT_SVG, sanitize=False).classes("nd-github-logo-svg")

            # Update left-hand sidebar category count badges
            by_cat = counts.get("profiles_by_category") or {}
            upd_by_cat = counts.get("profiles_updated_by_category") or {}
            badge_counts = {
                "outputs": counts.get("outputs", 0),
                "licenses": counts.get("licenses", 0),
                "prof_authentication": by_cat.get("authentication", 0),
                "prof_authorization": by_cat.get("authorization", 0),
                "prof_rate_limit": by_cat.get("rate_limit", 0),
                "prof_resolvers": by_cat.get("resolvers", 0),
                "prof_waf": by_cat.get("waf", 0),
                "prof_certificates": by_cat.get("certificates", 0),
                "prof_cache": by_cat.get("cache", 0),
                "prof_logging": by_cat.get("logging", 0),
                "prof_njs": by_cat.get("njs", 0),
                "apigw": counts.get("deployments_api_gateway", 0),
                "rplb": counts.get("deployments_reverse_proxy", 0),
                "stream": counts.get("deployments_stream", 0),
                "deployments": counts.get("compositions", 0),
                "sot_github": counts.get("github_profiles", 0),
            }
            for nav_key, bdg in nav_badges.items():
                val = int(badge_counts.get(nav_key, 0))
                bdg.set_text(str(val))
                set_nd_badge_variant(bdg, "emerald" if val > 0 else "neutral")

            updated_badge_counts = {
                "outputs": counts.get("outputs_updated", 0),
                "prof_authentication": upd_by_cat.get("authentication", 0),
                "prof_authorization": upd_by_cat.get("authorization", 0),
                "prof_rate_limit": upd_by_cat.get("rate_limit", 0),
                "prof_resolvers": upd_by_cat.get("resolvers", 0),
                "prof_waf": upd_by_cat.get("waf", 0),
                "prof_certificates": upd_by_cat.get("certificates", 0),
                "prof_cache": upd_by_cat.get("cache", 0),
                "prof_logging": upd_by_cat.get("logging", 0),
                "prof_njs": upd_by_cat.get("njs", 0),
                "apigw": counts.get("deployments_api_gateway_updated", 0),
                "rplb": counts.get("deployments_reverse_proxy_updated", 0),
                "stream": counts.get("deployments_stream_updated", 0),
                "deployments": counts.get("compositions_updated", 0),
            }
            for nav_key, upd_bdg in nav_updated_badges.items():
                upd_val = int(updated_badge_counts.get(nav_key, 0))
                upd_bdg.set_text(str(upd_val))
                set_nd_badge_variant(upd_bdg, "indigo")
                upd_bdg.set_visibility(upd_val > 0)

            invalid_badge_counts = {
                "apigw": counts.get("deployments_api_gateway_invalid", 0),
                "rplb": counts.get("deployments_reverse_proxy_invalid", 0),
                "stream": counts.get("deployments_stream_invalid", 0),
                "deployments": counts.get("compositions_invalid", 0),
            }
            for nav_key, inv_bdg in nav_invalid_badges.items():
                inv_val = int(invalid_badge_counts.get(nav_key, 0))
                inv_bdg.set_text(str(inv_val))
                set_nd_badge_variant(inv_bdg, "amber")
                inv_bdg.set_visibility(inv_val > 0)

            exp_cnt = int(counts.get("certificates_expired", 0))
            soon_cnt = int(counts.get("certificates_expiring_soon", 0))
            if tls_nav_icons.get("expired") is not None:
                tls_nav_icons["expired"].set_visibility(exp_cnt > 0)
            if tls_nav_icons.get("expiring") is not None:
                tls_nav_icons["expiring"].set_visibility(soon_cnt > 0)

            lic_exp_cnt = int(counts.get("licenses_expired", 0))
            lic_soon_cnt = int(counts.get("licenses_expiring_soon", 0))
            if license_nav_icons.get("expired") is not None:
                license_nav_icons["expired"].set_visibility(lic_exp_cnt > 0)
            if license_nav_icons.get("expiring") is not None:
                license_nav_icons["expiring"].set_visibility(lic_soon_cnt > 0)

            _update_nav_highlights()

        # ---------------- LEFT NAVIGATION SIDEBAR ----------------
        with ui.left_drawer(value=True, fixed=True, bordered=False).props("width=260 breakpoint=900").classes(
            "nd-sidebar p-3 flex flex-col justify-between"
        ) as left_drawer:
            with ui.column().classes("w-full gap-1"):
                for group_title, group_tooltip, items in NAV_GROUPS:
                    ui.label(group_title).classes("nd-section-label").tooltip(group_tooltip)
                    ordered_items = (
                        sorted(items, key=lambda it: it["label"].lower())
                        if group_title == "Profiles"
                        else items
                    )
                    for item in ordered_items:
                        k = item["key"]
                        btn_icon = item["icon"] or None
                        with ui.button(
                            item["label"],
                            icon=btn_icon,
                            on_click=lambda _, key=k: _navigate(key),
                        ).props("flat no-caps align=left").classes("nd-nav-btn") as btn:
                            if k == "sot_github":
                                ui.html(GITHUB_OCTOCAT_SVG, sanitize=False).classes("nd-nav-github-svg")
                            with ui.element("div").classes("nd-nav-badges"):
                                if k == "prof_certificates":
                                    exp_ic = (
                                        ui.icon("cancel", size="15px")
                                        .classes("text-red-500 shrink-0 nd-nav-tls-expired-icon")
                                        .tooltip("At least one TLS certificate has expired")
                                    )
                                    exp_ic.set_visibility(False)
                                    soon_ic = (
                                        ui.icon("error", size="15px")
                                        .classes("text-amber-500 shrink-0 nd-nav-tls-expiring-icon")
                                        .tooltip("At least one TLS certificate expires within 15 days")
                                    )
                                    soon_ic.set_visibility(False)
                                    tls_nav_icons["expired"] = exp_ic
                                    tls_nav_icons["expiring"] = soon_ic
                                if k == "licenses":
                                    l_exp_ic = (
                                        ui.icon("cancel", size="15px")
                                        .classes("text-red-500 shrink-0 nd-nav-license-expired-icon")
                                        .tooltip("At least one NGINX License has expired or is invalid")
                                    )
                                    l_exp_ic.set_visibility(False)
                                    l_soon_ic = (
                                        ui.icon("error", size="15px")
                                        .classes("text-amber-500 shrink-0 nd-nav-license-expiring-icon")
                                        .tooltip("At least one NGINX License expires within 15 days")
                                    )
                                    l_soon_ic.set_visibility(False)
                                    license_nav_icons["expired"] = l_exp_ic
                                    license_nav_icons["expiring"] = l_soon_ic
                                if k not in ("sot_github", "licenses"):
                                    upd_bdg = nd_badge(
                                        "0",
                                        variant="indigo",
                                        extra_classes="nd-nav-badge-pill nd-nav-updated-badge font-mono",
                                    )
                                    upd_bdg.tooltip(
                                        "Entries modified locally since pulled from GitHub or newly created and pending push"
                                    )
                                    upd_bdg.set_visibility(False)
                                    nav_updated_badges[k] = upd_bdg
                                if k in ("apigw", "rplb", "stream", "deployments"):
                                    inv_bdg = nd_badge(
                                        "0",
                                        variant="amber",
                                        extra_classes="nd-nav-badge-pill nd-nav-invalid-badge font-mono",
                                    )
                                    inv_bdg.tooltip("Invalid entries requiring attention")
                                    inv_bdg.set_visibility(False)
                                    nav_invalid_badges[k] = inv_bdg
                                nav_badges[k] = nd_badge("0", variant="neutral", extra_classes="nd-nav-badge font-mono")
                        if item.get("tooltip"):
                            btn.tooltip(item["tooltip"])
                        nav_buttons[k] = btn

            with ui.column().classes("w-full nd-subcard p-3 gap-1 mt-4"):
                ui.label("Target Specification").classes("text-[10px] font-bold uppercase nd-muted")
                ui.label("NGINX Declarative API v5.7").classes("text-xs font-semibold")
                ui.label("NIM 2.22+ · NGINX One · OAS 2.0–3.2").classes("text-[11px] nd-muted")

        # ---------------- RESIZABLE SAVED-IN-REDIS COLUMN + MAIN EDITING WORKSPACE ----------------
        initial_col_px = float(user_store.get("saved_col_width", 320))
        initial_col_px = max(220.0, min(640.0, initial_col_px))

        with ui.splitter(
            value=initial_col_px,
            limits=(220, 640),
            on_change=lambda e: user_store.update({"saved_col_width": float(e.value or 320)}),
        ).props("unit=px").classes("nd-workspace-splitter") as workspace_splitter:
            with workspace_splitter.before:
                saved_sidebar = ui.column().classes("nd-saved-panel w-full gap-0")
            with workspace_splitter.separator:
                ui.element("div").classes("w-1 h-8 rounded-full bg-slate-400/50")
            with workspace_splitter.after:
                main_workspace = ui.column().classes("nd-main-editor w-full")

        def _update_nav_highlights() -> None:
            curr = session_state["section"]
            for key, btn in nav_buttons.items():
                if key == curr:
                    btn.classes(add="nd-nav-btn-active")
                else:
                    btn.classes(remove="nd-nav-btn-active")

        def _edit_deployment(dep: dict[str, Any]) -> None:
            session_state["editing_deployment"] = dep
            uc = dep.get("use_case")
            target = "apigw" if uc == "api_gateway" else ("stream" if uc == "stream" else "rplb")
            _navigate(target, preserve_edit=True)

        def _on_deployment_saved(dep_id: str) -> None:
            session_state["last_saved_deployment_id"] = dep_id

        def _open_github_commit_ready() -> None:
            session_state["auto_open_github_commit"] = True
            _navigate("sot_github")

        def _navigate(section_key: str, preserve_edit: bool = False) -> None:
            if not preserve_edit:
                session_state["editing_deployment"] = None
            session_state["section"] = section_key
            _update_nav_highlights()
            active_editors.clear()
            saved_sidebar.clear()
            main_workspace.clear()

            with main_workspace:
                if section_key == "outputs":
                    render_output_profiles_view(
                        store=store,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "licenses":
                    render_licenses_view(
                        store=store,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key.startswith("prof_"):
                    cat = section_key.removeprefix("prof_")
                    render_profiles_view(
                        category=cat,
                        store=store,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "apigw":
                    render_apigw_view(
                        store=store,
                        initial_deployment=session_state["editing_deployment"],
                        on_saved=_on_deployment_saved,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "rplb":
                    render_rplb_view(
                        store=store,
                        initial_deployment=session_state["editing_deployment"],
                        on_saved=_on_deployment_saved,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "stream":
                    render_stream_view(
                        store=store,
                        initial_deployment=session_state["editing_deployment"],
                        on_saved=_on_deployment_saved,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "deployments":
                    render_deployments_view(
                        store=store,
                        selected_deployment_id=session_state["last_saved_deployment_id"],
                        on_edit_deployment=_edit_deployment,
                        on_data_changed=_refresh_status_bar,
                        is_dark_getter=_is_dark,
                        register_editor=_register_editor,
                        saved_container=saved_sidebar,
                    )
                elif section_key == "sot_github":
                    auto_open_gh = bool(session_state.pop("auto_open_github_commit", False))
                    render_github_view(
                        store=store,
                        on_data_changed=_refresh_status_bar,
                        saved_container=saved_sidebar,
                        auto_open_pending=auto_open_gh,
                    )

        _refresh_status_bar()
        _navigate("outputs")
