"""Automated NiceGUI SPA UI interaction tests across resizable split layout, Add/Edit master-detail flow, badges, and TLS."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from app.store import RedisStore, resolve_output_submission_timeout
from app.ui.shell import mount_spa_page


def _assert_right_editor_empty(main_editor: ui.column) -> None:
    """Assert no cards or input controls are rendered in the right-hand edit area."""
    assert not any(isinstance(el, (ui.card, ui.input)) for el in main_editor.descendants())


def _click_sidebar_add(user, saved_panel: ui.column) -> None:
    add_btn = next(
        b for b in saved_panel.descendants() if isinstance(b, ui.button) and b.text == "Add"
    )
    UserInteraction(user, {add_btn}, ui.button).click()


@pytest.mark.asyncio
async def test_spa_navigation_badges_sot_and_devportal_expansion(fake_store: RedisStore) -> None:
    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        await user.should_see("NGINX Declarative Studio")
        await user.should_see("Output Profiles")
        await user.should_not_see("Output Profiles (.output)")
        await user.should_not_see("Compose Full JSON")
        await user.should_see("Profiles")

        # Verify every left-menu entry across Output, Profiles, Deployments, and Composer has a contextual help tooltip
        all_tooltips = list(user.find(ui.tooltip).elements)
        nav_btns = [b for b in user.find(ui.button).elements if "nd-nav-btn" in b._classes]
        assert len(nav_btns) == 13
        for nav_btn in nav_btns:
            btn_tooltips = [t for t in all_tooltips if t._props.get("target") == f"#{nav_btn.html_id}"]
            assert len(btn_tooltips) == 1 and btn_tooltips[0].text.strip()
            assert btn_tooltips[0]._props.get("anchor") == "top middle"
            assert btn_tooltips[0]._props.get("self") == "bottom middle"

        # Verify resizable horizontal splitter (unit=px) + independent Available Entries & Main Editor panes
        left_drawer = next(iter(user.find(ui.left_drawer).elements))
        splitter = next(el for el in user.find(ui.splitter).elements if "nd-workspace-splitter" in el._classes)
        assert splitter._props.get("unit") == "px"
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)
        await user.should_not_see("Saved in Redis")
        assert any("Available Entries (0)" in str(getattr(c, "text", "")) for c in saved_panel.descendants())
        assert not any("Available Entries" in str(getattr(c, "text", "")) for c in main_editor.descendants())

        # Pressing top-left 'menu' (three lines) hides BOTH left menu and 'Available Entries' column; pressing again restores both
        menu_btn = next(b for b in user.find(ui.button).elements if b._props.get("icon") == "menu")
        UserInteraction(user, {menu_btn}, ui.button).click()
        assert left_drawer.value is False
        assert saved_panel.visible is False
        assert "nd-saved-collapsed" in splitter._classes

        UserInteraction(user, {menu_btn}, ui.button).click()
        assert left_drawer.value is True
        assert saved_panel.visible is True
        assert "nd-saved-collapsed" not in splitter._classes

        # Right side starts empty until a Saved in Redis entry is selected or 'Add' is clicked
        _assert_right_editor_empty(main_editor)

        # Click 'Add' in Output Profiles: right editor appears with empty mandatory Profile Name
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Create Output Profile")
        out_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Profile Name *")
        assert out_name_inp.value == ""

        # Verify contextual tooltips are rendered above the field/pointer and GitOps Sync Interval defaults to 0
        tooltips = list(user.find(ui.tooltip).elements)
        assert len(tooltips) >= 8
        assert all(t._props.get("anchor") == "top middle" and t._props.get("self") == "bottom middle" for t in tooltips)

        # Saving with empty mandatory name is blocked
        user.find(kind=ui.button, content="Save Output Profile to Redis").click()
        assert len(fake_store.list_outputs()) == 0

        # Populate mandatory name and UI-only Submission Timeout (for both NGINX One Console and NIM) and save Output Profile
        target_toggle = next(
            t for t in user.find(ui.toggle).elements if "nginxone" in (t.options if isinstance(t.options, dict) else {})
        )
        target_toggle.set_value("nginxone")
        n1_timeout_inp = next(
            num for num in user.find(ui.number).elements if num._props.get("label") == "Submission Timeout (s)"
        )
        assert int(n1_timeout_inp.value) == 120
        n1_timeout_inp.set_value(180)

        target_toggle2 = next(
            t for t in user.find(ui.toggle).elements if "nginxone" in (t.options if isinstance(t.options, dict) else {})
        )
        target_toggle2.set_value("nms")
        nim_timeout_inp = next(
            num for num in user.find(ui.number).elements if num._props.get("label") == "Submission Timeout (s)"
        )
        assert int(nim_timeout_inp.value) == 120
        nim_timeout_inp.set_value(240)

        out_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Profile Name *")
        out_name_inp.set_value("Production NIM Control Plane")
        user.find(kind=ui.button, content="Save Output Profile to Redis").click()
        await user.should_see("Update in Redis")
        outputs = fake_store.list_outputs()
        assert len(outputs) == 1
        assert outputs[0]["output"]["nms"]["synctime"] == 0
        # UI timeout must NOT leak into the declarative .output payload
        assert "timeout" not in outputs[0]["output"]
        assert "nms_timeout" not in outputs[0]["output"]
        assert "timeout" not in outputs[0]["output"]["nms"]
        assert outputs[0]["ui_meta"] == {"nms_timeout": 240, "nginxone_timeout": 180, "submission_timeout": 240}
        assert resolve_output_submission_timeout(outputs[0]) == 240.0

        # Toggle Dark / Light theme
        user.find(kind=ui.button, content="Light").click()
        await user.should_see("Dark")
        user.find(kind=ui.button, content="Dark").click()
        await user.should_see("Light")

        # Navigate through all Reusable Profile sections: verify right side starts empty, Add shows empty mandatory name, then save
        for nav_label, expected_heading, cat_key, name_label, sample_name in [
            ("Authentication", "Authentication Profiles", "authentication", "Profile Name * (alphanumeric, '-', '_')", "corp_jwt_auth"),
            ("Authorization", "Authorization Profiles", "authorization", "Authorization Profile Name *", "jwt_admin_rbac"),
            ("Rate Limiting", "Rate Limiting Profiles", "rate_limit", "Rate Limit Zone Name *", "per_client_100rps"),
            ("DNS Resolvers", "DNS Resolver Profiles", "resolvers", "Resolver Profile Name *", "coredns_internal"),
            ("WAF Policies", "F5 WAF Policies & Log Profiles", "waf", "WAF Policy Name *", "strict_api_waf"),
            ("TLS", "TLS", "certificates", "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)", "edge_tls_cert"),
            ("Cache Profiles", "Cache Profiles", "cache", "Cache Profile Name * (alphanumeric, '-', '_')", "edge_response_cache"),
            ("Log Profiles", "Log Profiles", "logging", "Log Profile Name * (alphanumeric, '-', '_')", "edge_http_log"),
        ]:
            user.find(kind=ui.button, content=nav_label).click()
            _assert_right_editor_empty(main_editor)
            _click_sidebar_add(user, saved_panel)
            await user.should_see(expected_heading)
            prof_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == name_label)
            assert prof_inp.value == ""
            # Mandatory check blocks empty save
            user.find(kind=ui.button, content="Save Profile to Redis").click()
            assert len(fake_store.list_profiles(cat_key)) == 0
            # Enter name and save
            prof_inp.set_value(sample_name)
            user.find(kind=ui.button, content="Save Profile to Redis").click()
            await user.should_see("Update Profile in Redis")
            assert len(fake_store.list_profiles(cat_key)) == 1
            # Verify compact Saved in Redis row: no ID text, sky-blue type balloon on the left of profile name, and copy/edit/delete icons on same row
            assert not any("ID:" in str(getattr(c, "text", "")) for c in saved_panel.descendants())
            item_row = next(el for el in saved_panel.descendants() if isinstance(el, ui.row) and "nd-saved-item" in el._classes)
            row_children = list(item_row.default_slot.children)
            assert len(row_children) == 2
            left_children = list(row_children[0].default_slot.children)
            assert isinstance(left_children[0], ui.badge) and "nd-badge-sky" in left_children[0]._classes
            assert isinstance(left_children[1], ui.label)
            action_icons = [b._props.get("icon") for b in row_children[1].descendants() if isinstance(b, ui.button)]
            assert action_icons == ["content_copy", "edit", "delete_outline"]

        # Navigate to API Gateway Builder: right side starts empty until Add is clicked
        user.find(kind=ui.button, content="API Gateway").click()
        await user.should_see("Available Entries (0)")
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        await user.should_see("API Gateway Builder")
        await user.should_see("Petstore Inventory API")

        # Section 2: when Inline YAML/JSON/File Upload is selected, Source-of-Truth Auth Profile is hidden; shown only when Remote GitOps URL is selected
        assert not any(
            s._props.get("label") == "Source-of-Truth Auth Profile (Redis)" for s in user.find(ui.select).elements
        )
        oas_source_toggle = next(
            t for t in user.find(ui.toggle).elements if "inline" in (t.options if isinstance(t.options, dict) else {})
            and "Remote GitOps HTTP(S) URL" in str(t.options)
        )
        oas_source_toggle.set_value("url")
        assert any(
            s._props.get("label") == "Source-of-Truth Auth Profile (Redis)" for s in user.find(ui.select).elements
        )
        oas_source_toggle2 = next(
            t for t in user.find(ui.toggle).elements if "inline" in (t.options if isinstance(t.options, dict) else {})
            and "Remote GitOps HTTP(S) URL" in str(t.options)
        )
        oas_source_toggle2.set_value("inline")
        assert not any(
            s._props.get("label") == "Source-of-Truth Auth Profile (Redis)" for s in user.find(ui.select).elements
        )

        # Section 4a: Per-URI Client Authentication starts empty with "Attach Authentication Profile" button, matching Authorization & Rate Limiting
        assert not any(
            s._props.get("label") == "Authentication Profile" for s in user.find(ui.select).elements
        )
        user.find(kind=ui.button, content="Attach Authentication Profile").click()
        auth_prof_sel = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Authentication Profile"
        )
        assert auth_prof_sel.value == ["corp_jwt_auth"]
        auth_row_del_btn = next(
            b for b in auth_prof_sel.parent_slot.parent.descendants()
            if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        )
        UserInteraction(user, {auth_row_del_btn}, ui.button).click()
        assert not any(
            s._props.get("label") == "Authentication Profile" for s in user.find(ui.select).elements
        )
        user.find(kind=ui.button, content="Attach Authentication Profile").click()
        auth_prof_sel2 = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Authentication Profile"
        )
        assert auth_prof_sel2.value == ["corp_jwt_auth"]

        agw_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        assert agw_name_inp.value == ""
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        assert len(fake_store.list_deployments("api_gateway")) == 0

        devportal_exp = next(
            el for el in user.find(ui.expansion).elements if el._props.get("label") == "Developer Portal"
        )
        assert devportal_exp.value is False  # starts closed by default

        devportal_exp.open()
        assert devportal_exp.value is True

        user.find(kind=ui.switch, content="Publish Developer Portal").click()
        await user.should_see("Portal Type")
        assert devportal_exp.value is True  # stays open after enabling!

        portal_select = next(
            el for el in user.find(ui.select).elements if el._props.get("label") == "Portal Type"
        )
        portal_select.set_value("backstage")
        await user.should_see("Component Name *")
        assert devportal_exp.value is True  # stays open after changing portal type!

        agw_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        agw_name_inp.set_value("Petstore API Gateway")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Available Entries (1)")
        saved_agw = fake_store.list_deployments("api_gateway")
        assert len(saved_agw) == 1
        assert saved_agw[0]["declaration"]["http"]["servers"][0]["locations"][0]["apigateway"]["authentication"]["client"] == [
            {"profile": "corp_jwt_auth"}
        ]

        # Navigate to Reverse Proxy / LB Builder: right side starts empty until Add is clicked
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("Available Entries (0)")
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Reverse Proxy & Load Balancer Builder")
        rp_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        assert rp_name_inp.value == ""
        rp_name_inp.set_value("Web App Reverse Proxy & Load Balancer")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Available Entries (1)")
        assert len(fake_store.list_deployments("reverse_proxy")) == 1

        # Also add a Stream Log Profile with a bundled custom log_format, then attach it in Stream (TCP / UDP)
        user.find(kind=ui.button, content="Log Profiles").click()
        _click_sidebar_add(user, saved_panel)
        scope_toggle = next(
            t for t in user.find(ui.toggle).elements if "stream" in (t.options if isinstance(t.options, dict) else {})
        )
        scope_toggle.set_value("stream")
        fmt_mode_toggle = next(
            t for t in user.find(ui.toggle).elements if "custom" in (t.options if isinstance(t.options, dict) else {})
        )
        fmt_mode_toggle.set_value("custom")
        stream_lp_inp = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Log Profile Name * (alphanumeric, '-', '_')"
        )
        stream_lp_inp.set_value("stream_audit_log")
        user.find(kind=ui.button, content="Save Profile to Redis").click()
        assert len(fake_store.list_profiles("logging")) == 2

        # Navigate to Stream (TCP / UDP) Builder: right side starts empty until Add is clicked
        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
        await user.should_see("Available Entries (0)")
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Stream Servers Builder (TCP / UDP)")

        # Verify Stream Upstream & Stream Listener snippet expansions stay open when toggling modes
        up_snip_exp = next(
            el for el in user.find(ui.expansion).elements
            if el._props.get("label") == "Load Balancing Algorithm / Upstream Snippet (optional)"
        )
        assert up_snip_exp.value is False
        up_snip_exp.open()
        assert up_snip_exp.value is True
        for mode_val, expected_label in [
            ("inline", "Stream Upstream Directives"),
            ("url", "Snippet Source of Truth URL *"),
            ("none", None),
        ]:
            up_snip_toggle = next(
                t for t in up_snip_exp.descendants() if isinstance(t, ui.toggle)
            )
            up_snip_toggle.set_value(mode_val)
            assert up_snip_exp.value is True
            if expected_label:
                await user.should_see(expected_label)

        srv_snip_exp = next(
            el for el in user.find(ui.expansion).elements
            if el._props.get("label") == "Stream Timeouts, UDP Responses & Custom Snippet (optional)"
        )
        assert srv_snip_exp.value is False
        srv_snip_exp.open()
        assert srv_snip_exp.value is True
        for mode_val, expected_label in [
            ("inline", "Stream Server Directives"),
            ("url", "Snippet Source of Truth URL *"),
            ("none", None),
        ]:
            srv_snip_toggle = next(
                t for t in srv_snip_exp.descendants() if isinstance(t, ui.toggle)
            )
            srv_snip_toggle.set_value(mode_val)
            assert srv_snip_exp.value is True
            if expected_label:
                await user.should_see(expected_label)

        stream_log_selects = [
            s for s in user.find(ui.select).elements if s._props.get("label") == "Stream Log Profile (from Redis)"
        ]
        assert len(stream_log_selects) == 2
        assert set(stream_log_selects[0].options.keys()) == {"", "stream_audit_log"}
        stream_log_selects[0].set_value("stream_audit_log")
        stream_log_selects[1].set_value("stream_audit_log")
        st_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        assert st_name_inp.value == ""
        st_name_inp.set_value("TCP & UDP Stream Load Balancer")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Available Entries (1)")
        saved_stream_deps = fake_store.list_deployments("stream")
        assert len(saved_stream_deps) == 1
        assert saved_stream_deps[0]["declaration"]["layer4"]["servers"][0]["log"]["access"]["format"] == "custom_telemetry"
        assert saved_stream_deps[0]["declaration"]["layer4"]["servers"][1]["log"]["access"]["format"] == "custom_telemetry"
        assert saved_stream_deps[0]["declaration"]["layer4"]["logformats"][0]["name"] == "custom_telemetry"

        # Click delete inside "Available Entries (1)" -> confirmation dialog -> Delete returns right side to empty!
        del_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        )
        UserInteraction(user, {del_btn}, ui.button).click()
        await user.should_see("Confirm Deletion")
        user.find(kind=ui.button, content="Cancel").click()
        assert len(fake_store.list_deployments("stream")) == 1

        UserInteraction(user, {del_btn}, ui.button).click()
        await user.should_see("Confirm Deletion")
        user.find(kind=ui.button, content="Delete").click()
        await user.should_see("Available Entries (0)")
        assert len(fake_store.list_deployments("stream")) == 0
        _assert_right_editor_empty(main_editor)

        # Re-add Stream deployment for Composer
        _click_sidebar_add(user, saved_panel)
        st_name_inp2 = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        st_name_inp2.set_value("TCP & UDP Stream Load Balancer")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Available Entries (1)")

        # Navigate to Composer: right side starts empty until Add is clicked; mandatory empty name; saves to Redis
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        await user.should_see("Available Entries (0)")
        _assert_right_editor_empty(main_editor)

        _click_sidebar_add(user, saved_panel)
        await user.should_see("Full Declaration Composer")
        await user.should_not_see(".output")
        await user.should_not_see(".declaration")
        comp_name_inp = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Profile / Composer Name *"
        )
        assert comp_name_inp.value == ""
        user.find(kind=ui.button, content="Save Composer to Redis").click()
        assert len(fake_store.list_compositions()) == 0

        comp_name_inp.set_value("Prod Edge Full Config")
        user.find(kind=ui.button, content="Save Composer to Redis").click()
        await user.should_see("Update Composer")
        await user.should_see("Available Entries (1)")
        assert len(fake_store.list_compositions()) == 1
        assert not any("ID:" in str(getattr(c, "text", "")) for c in saved_panel.descendants())

        # Verify pushing Composer to /v5.7/config uses the Output Profile's UI-internal Submission Timeout (240s)
        captured_timeouts: list[Any] = []

        class _MockTimeoutClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                captured_timeouts.append(kwargs.get("timeout"))

            async def __aenter__(self) -> "_MockTimeoutClient":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def request(self, method: str, url: str, json: Any = None) -> Any:
                raise httpx.ReadTimeout("WAF policy compilation still in progress")

        orig_async_client = httpx.AsyncClient
        httpx.AsyncClient = _MockTimeoutClient  # type: ignore[assignment]
        try:
            push_exp = next(
                el
                for el in user.find(ui.expansion).elements
                if "Submit Directly" in str(el._props.get("label") or "")
            )
            push_exp.open()
            user.find(kind=ui.button, content="Push to /v5.7/config").click()
            await asyncio.sleep(0.1)
            assert captured_timeouts == [240.0]
            await user.should_see("Communication timeout after 240s")
        finally:
            httpx.AsyncClient = orig_async_client  # type: ignore[assignment]
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_stream_builder_upstream_rename_and_delete_keeps_listeners_synced(fake_store: RedisStore) -> None:
    """Reproduce deleting an upstream pool + renaming the remaining pool ('Sample DNS LB') without breaking listener selects."""
    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Stream Servers Builder (TCP / UDP)")

        # 1. Delete the second upstream pool (dns_udp_pool) -> dns_udp_listener auto-rebinds to postgres_tcp_pool
        up_card = next(
            el
            for el in user.find(ui.card).elements
            if any("1. Stream Upstream Pools" in str(getattr(c, "text", "")) for c in el.descendants())
        )
        up_del_btns = [
            b for b in up_card.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        ]
        assert len(up_del_btns) == 2
        UserInteraction(user, {up_del_btns[1]}, ui.button).click()

        target_up_selects = [
            s for s in user.find(ui.select).elements if s._props.get("label") == "Target Stream Upstream *"
        ]
        assert len(target_up_selects) == 2

        # 2. Delete Stream Listener #1 (postgres_tcp_listener), leaving dns_udp_listener
        srv_card = next(
            el
            for el in user.find(ui.card).elements
            if any("2. Stream TCP / UDP Listeners" in str(getattr(c, "text", "")) for c in el.descendants())
        )
        srv_del_btns = [
            b for b in srv_card.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        ]
        assert len(srv_del_btns) == 2
        UserInteraction(user, {srv_del_btns[0]}, ui.button).click()

        # 3. Rename remaining upstream pool from 'postgres_tcp_pool' to 'dns_pool'
        pool_name_input = next(
            inp
            for inp in user.find(ui.input).elements
            if inp._props.get("label") == "Upstream Pool Name * (alphanumeric/_/-)"
        )
        pool_name_input.set_value("dns_pool")

        rem_select = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Target Stream Upstream *"
        )
        assert rem_select.value == "dns_pool"
        await user.should_see("v5.7 Schema Valid")

        # 4. Save deployment to Redis and verify clean compilation
        dep_name_input = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *"
        )
        dep_name_input.set_value("Sample DNS LB")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Available Entries (1)")

        saved = fake_store.list_deployments("stream")
        assert len(saved) == 1
        assert saved[0]["name"] == "Sample DNS LB"
        assert saved[0]["declaration"]["layer4"]["upstreams"][0]["name"] == "dns_pool"
        assert saved[0]["declaration"]["layer4"]["servers"][0]["upstream"] == "dns_pool"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_tls_toggle_all_builders_and_in_place_deployment_update(fake_store: RedisStore) -> None:
    """Verify idle-until-selected, Add button, TLS panels, mTLS-only filter, and in-place Update Deployment."""
    fake_store.save_profile(
        category="authentication",
        name="jwt_only_prof",
        subtype="client",
        data={"name": "jwt_only_prof", "type": "jwt", "jwt": {"realm": "API", "key": "https://idp.example.com/jwks.json"}},
    )
    fake_store.save_profile(
        category="authentication",
        name="mtls_only_prof",
        subtype="client",
        data={"name": "mtls_only_prof", "type": "mtls", "mtls": {"enabled": "on", "client_certificates": "ca_bundle"}},
    )

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        await user.should_see("Composer")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # 1. API Gateway: starts empty on right; click Add -> TLS ON -> mTLS dropdown lists ONLY mTLS profiles
        user.find(kind=ui.button, content="API Gateway").click()
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        user.find(kind=ui.switch, content="TLS / HTTPS").click()
        await user.should_see("TLS Termination Settings (Certificate, Key, Protocols & Ciphers)")
        await user.should_see("SSL Ciphers (optional)")
        await user.should_see("2. OpenAPI / Swagger Specification (OAS 2.0, 3.0.x, 3.1.x, 3.2.x)")
        agw_mtls_sel = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Client mTLS Profile (optional)"
        )
        assert set(agw_mtls_sel.options.keys()) == {"", "mtls_only_prof"}
        assert "jwt_only_prof" not in agw_mtls_sel.options
        user.find(kind=ui.switch, content="TLS / HTTPS").click()
        dep_name_inp = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *"
        )
        dep_name_inp.set_value("Petstore API Gateway")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        orig_agw = fake_store.list_deployments("api_gateway")
        assert len(orig_agw) == 1
        orig_id = orig_agw[0]["id"]

        # Re-navigate to API Gateway -> right side is empty again until Saved in Redis entry is selected
        user.find(kind=ui.button, content="API Gateway").click()
        _assert_right_editor_empty(main_editor)

        # Click 'edit' icon on the existing deployment in the vertical 'Saved in Redis (1)' column -> opens & updates in-place
        edit_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
        )
        UserInteraction(user, {edit_btn}, ui.button).click()
        await user.should_see("Update Deployment")
        await user.should_not_see("Save Deployment to Redis")

        dep_name_inp2 = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *"
        )
        dep_name_inp2.set_value("Petstore API Gateway v2")
        user.find(kind=ui.button, content="Update Deployment").click()

        updated_agw = fake_store.list_deployments("api_gateway")
        assert len(updated_agw) == 1
        assert updated_agw[0]["id"] == orig_id
        assert updated_agw[0]["name"] == "Petstore API Gateway v2"

        # 2. Reverse Proxy / LB: starts empty -> click Add -> Layer 4 mode removed, TLS panel opens, mTLS-only filter
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        await user.should_not_see("Layer 4 TCP / UDP Stream")
        user.find(kind=ui.switch, content="TLS Termination").click()
        await user.should_see("TLS Termination Settings (Certificate, Key, Protocols & Ciphers)")
        await user.should_see("SSL Ciphers (optional)")
        await user.should_see("Routing Locations (1)")
        rp_mtls_sel = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Client mTLS Profile (optional)"
        )
        assert set(rp_mtls_sel.options.keys()) == {"", "mtls_only_prof"}

        # 3. Stream (TCP / UDP): starts empty -> click Add -> TLS panel opens cleanly, mTLS-only filter
        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
        _assert_right_editor_empty(main_editor)
        _click_sidebar_add(user, saved_panel)
        user.find(kind=ui.switch, content="TLS Termination (SSL over TCP)").click()
        await user.should_see("TLS Termination Settings (Certificate, Key, Protocols & Ciphers)")
        await user.should_see("SSL Ciphers (optional)")
        await user.should_see("Stream Listener #2")
        st_mtls_sel = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Client mTLS Profile (optional)"
        )
        assert set(st_mtls_sel.options.keys()) == {"", "mtls_only_prof"}
        await asyncio.sleep(0.05)
