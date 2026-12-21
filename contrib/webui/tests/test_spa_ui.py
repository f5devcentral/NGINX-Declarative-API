"""Automated NiceGUI SPA UI interaction tests across resizable split layout, Add/Edit master-detail flow, badges, and TLS."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from app.config import Settings
from app.license_inspector import build_sample_nginx_license_jwt
from app.store import RedisStore, resolve_output_submission_timeout
from app.ui.shell import mount_spa_page
from tests.test_njs_checker import _write_mock_njs_bin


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

        # Verify every left-menu entry across Output, NGINX Licenses, Profiles, Deployments, Composer, and Source of Truth has a contextual help tooltip
        all_tooltips = list(user.find(ui.tooltip).elements)
        nav_btns = [b for b in user.find(ui.button).elements if "nd-nav-btn" in b._classes]
        assert len(nav_btns) == 16
        # Verify left-hand 'Profiles' category items are rendered in strict alphabetical order
        left_drawer = next(iter(user.find(ui.left_drawer).elements))
        ordered_nav_btns = [
            b for b in left_drawer.descendants() if isinstance(b, ui.button) and "nd-nav-btn" in b._classes
        ]
        assert ordered_nav_btns[0].text == "Output Profiles"
        assert ordered_nav_btns[1].text == "NGINX Licenses"
        profile_nav_labels = [b.text for b in ordered_nav_btns[2:11]]
        assert profile_nav_labels == [
            "Authentication",
            "Authorization",
            "Cache Profiles",
            "DNS Resolvers",
            "Log Profiles",
            "NGINX JavaScript",
            "Rate Limiting",
            "TLS",
            "WAF Policies",
        ]
        assert profile_nav_labels == sorted(profile_nav_labels, key=str.lower)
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
            ("NGINX JavaScript", "NGINX JavaScript (njs) Profiles", "njs", "njs Profile Name * (alphanumeric, '-', '_')", "njs_edge_handlers"),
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
            # Verify compact Available Entries row: selection checkbox, sky-blue type balloon on the left of profile name, and copy/edit/clone/delete icons on same row
            assert not any("ID:" in str(getattr(c, "text", "")) for c in saved_panel.descendants())
            item_row = next(el for el in saved_panel.descendants() if isinstance(el, ui.row) and "nd-saved-item" in el._classes)
            row_children = [c for c in item_row.default_slot.children if not isinstance(c, ui.tooltip)]
            assert len(row_children) == 3
            assert isinstance(row_children[0], ui.checkbox) and "nd-entry-select-checkbox" in row_children[0]._classes
            left_children = list(row_children[1].default_slot.children)
            assert isinstance(left_children[0], ui.badge) and "nd-badge-sky" in left_children[0]._classes
            assert isinstance(left_children[1], ui.label)
            action_icons = [b._props.get("icon") for b in row_children[2].descendants() if isinstance(b, ui.button)]
            assert action_icons == ["content_copy", "edit", "control_point_duplicate", "delete_outline"]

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
        corp_jwt_rec = fake_store.find_profile_by_name("authentication", "corp_jwt_auth")
        assert corp_jwt_rec is not None
        user.find(kind=ui.button, content="Attach Authentication Profile").click()
        auth_prof_sel = next(
            s for s in user.find(ui.select).elements if s._props.get("label") == "Authentication Profile"
        )
        assert auth_prof_sel.value == [corp_jwt_rec["id"]]
        assert auth_prof_sel.options[corp_jwt_rec["id"]] == "corp_jwt_auth"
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
        assert auth_prof_sel2.value == [corp_jwt_rec["id"]]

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

        stream_lp_rec = fake_store.find_profile_by_name("logging", "stream_audit_log", subtype="stream")
        assert stream_lp_rec is not None
        stream_log_selects = [
            s for s in user.find(ui.select).elements if s._props.get("label") == "Stream Log Profile (from Redis)"
        ]
        assert len(stream_log_selects) == 2
        assert stream_log_selects[0].options == {"": "(None)", stream_lp_rec["id"]: "stream_audit_log"}
        stream_log_selects[0].set_value(stream_lp_rec["id"])
        stream_log_selects[1].set_value(stream_lp_rec["id"])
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

        # Verify 'Copy JSON' button in Full Declaration Composer invokes universal HTTP/HTTPS clipboard helper
        copy_json_btn = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and "nd-copy-json-btn" in b._classes
        )
        UserInteraction(user, {copy_json_btn}, ui.button).click()
        await user.should_see("Declarative JSON copied")

        # Verify 'Publish' button (renamed from 'Push to /v5.7/config') opens the 6-stage modal
        # (DNS Resolution, HTTP(S) Connection, Sending, Waiting, Receiving, Results) and honors 240s Submission Timeout
        captured_timeouts: list[Any] = []
        mock_mode: dict[str, str] = {"mode": "timeout"}

        class _MockDapiClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                captured_timeouts.append(kwargs.get("timeout"))

            async def __aenter__(self) -> "_MockDapiClient":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def request(self, method: str, url: str, json: Any = None) -> Any:
                if mock_mode["mode"] == "timeout":
                    raise httpx.ReadTimeout("WAF policy compilation still in progress")
                if mock_mode["mode"] == "http_error":
                    return httpx.Response(422, json={"code": 422, "message": "Invalid upstream origin"})
                return httpx.Response(200, json={"code": 200, "configUid": "cfg-prod-99", "message": "applied"})

        orig_async_client = httpx.AsyncClient
        httpx.AsyncClient = _MockDapiClient  # type: ignore[assignment]
        try:
            push_exp = next(
                el
                for el in user.find(ui.expansion).elements
                if "Submit Directly" in str(el._props.get("label") or "")
            )
            push_exp.open()
            await user.should_not_see("Push to /v5.7/config")

            # 1. Timeout scenario
            user.find(kind=ui.button, content="Publish").click()
            await user.should_see("Publish Failed — Timeout")
            await user.should_see("DNS Resolution")
            await user.should_see("HTTP(S) Connection")
            await user.should_see("Sending")
            await user.should_see("Waiting")
            await user.should_see("Receiving")
            await user.should_see("Results")
            await user.should_see("Communication timeout after 240s")
            assert captured_timeouts == [240.0]
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-dapi-publish-modal-close-btn" in b._classes)},
                ui.button,
            ).click()

            # 2. HTTP 422 error response scenario
            mock_mode["mode"] = "http_error"
            user.find(kind=ui.button, content="Publish").click()
            await user.should_see("Publish Failed (HTTP 422)")
            await user.should_see("Invalid upstream origin")
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-dapi-publish-modal-close-btn" in b._classes)},
                ui.button,
            ).click()

            # 3. HTTP 200 OK scenario
            mock_mode["mode"] = "ok"
            user.find(kind=ui.button, content="Publish").click()
            await user.should_see("Publish Succeeded (HTTP 200)")
            await user.should_see("Results — OK (HTTP 200)")
            await user.should_see("cfg-prod-99")
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-dapi-publish-modal-close-btn" in b._classes)},
                ui.button,
            ).click()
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
    jwt_prof = fake_store.save_profile(
        category="authentication",
        name="jwt_only_prof",
        subtype="client",
        data={"name": "jwt_only_prof", "type": "jwt", "jwt": {"realm": "API", "key": "https://idp.example.com/jwks.json"}},
    )
    mtls_prof = fake_store.save_profile(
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
        assert agw_mtls_sel.options == {"": "(None)", mtls_prof["id"]: "mtls_only_prof"}
        assert jwt_prof["id"] not in agw_mtls_sel.options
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
        assert rp_mtls_sel.options == {"": "(None)", mtls_prof["id"]: "mtls_only_prof"}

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
        assert st_mtls_sel.options == {"": "(None)", mtls_prof["id"]: "mtls_only_prof"}
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_available_entries_realtime_search_clear_and_quick_edit(fake_store: RedisStore) -> None:
    """Verify real-time case-insensitive filtering while typing, clear ('x') button, and quick search-and-edit."""
    fake_store.save_profile(
        category="authentication",
        name="Corp_JWT_Users",
        subtype="client",
        data={"name": "Corp_JWT_Users", "type": "jwt", "jwt": {"realm": "API", "key": "https://idp.example.com/jwks.json"}},
    )
    fake_store.save_profile(
        category="authentication",
        name="Partner_OIDC_SSO",
        subtype="client",
        data={
            "name": "Partner_OIDC_SSO",
            "type": "oidc",
            "oidc": {
                "issuer": "https://idp.example.com",
                "client_id": "cid",
                "client_secret": "csec",
                "redirect_uri": "/oidc_callback",
            },
        },
    )
    fake_store.save_profile(
        category="authentication",
        name="Internal_mTLS_Gateway",
        subtype="client",
        data={"name": "Internal_mTLS_Gateway", "type": "mtls", "mtls": {"enabled": "on", "client_certificates": "ca_bundle"}},
    )
    fake_store.save_output(
        name="Staging NIM Output",
        output_data={"type": "nms", "nms": {"url": "https://nim.example.com", "instancegroup": "stg"}},
    )

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        user.find(kind=ui.button, content="Authentication").click()
        await user.should_see("Available Entries (3)")
        await user.should_see("Corp_JWT_Users")
        await user.should_see("Partner_OIDC_SSO")
        await user.should_see("Internal_mTLS_Gateway")
        _assert_right_editor_empty(main_editor)

        search_inp = next(
            inp for inp in saved_panel.descendants() if isinstance(inp, ui.input) and "nd-entries-search" in inp._classes
        )
        clear_btn = next(
            b for b in search_inp.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "close"
        )
        assert search_inp.value == ""
        assert clear_btn.visible is False

        # Real-time character-by-character filtering (case-insensitive) without recreating search_inp
        search_inp.set_value("o")
        assert clear_btn.visible is True
        await user.should_see("Available Entries (2/3)")
        await user.should_see("Corp_JWT_Users")
        await user.should_see("Partner_OIDC_SSO")
        await user.should_not_see("Internal_mTLS_Gateway")

        search_inp.set_value("oIdC")
        assert next(
            inp for inp in saved_panel.descendants() if isinstance(inp, ui.input) and "nd-entries-search" in inp._classes
        ) is search_inp
        await user.should_see("Available Entries (1/3)")
        await user.should_see("Partner_OIDC_SSO")
        await user.should_not_see("Corp_JWT_Users")
        await user.should_not_see("Internal_mTLS_Gateway")

        # Quick search-and-edit: click edit on the filtered entry, update in place, and verify filter persists
        edit_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
        )
        UserInteraction(user, {edit_btn}, ui.button).click()
        await user.should_see("Edit Profile")
        prof_name_inp = next(
            inp for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Profile Name * (alphanumeric, '-', '_')"
        )
        assert prof_name_inp.value == "Partner_OIDC_SSO"
        prof_name_inp.set_value("Partner_OIDC_SSO_v2")
        user.find(kind=ui.button, content="Update Profile in Redis").click()
        await user.should_see("Available Entries (1/3)")
        await user.should_see("Partner_OIDC_SSO_v2")
        await user.should_not_see("Corp_JWT_Users")

        # Re-resolve search_inp & clear_btn after save re-render; verify no-match message and 'x' clear icon
        search_inp = next(
            inp for inp in saved_panel.descendants() if isinstance(inp, ui.input) and "nd-entries-search" in inp._classes
        )
        clear_btn = next(
            b for b in search_inp.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "close"
        )
        assert search_inp.value == "oIdC"
        assert clear_btn.visible is True

        search_inp.set_value("no_such_entry_xyz")
        await user.should_see("Available Entries (0/3)")
        await user.should_see("No entries matching 'no_such_entry_xyz'.")
        assert clear_btn.visible is True

        # Click the 'x' clear button -> empties search field and restores all entries immediately
        UserInteraction(user, {clear_btn}, ui.button).click()
        assert search_inp.value == ""
        assert clear_btn.visible is False
        await user.should_see("Available Entries (3)")
        await user.should_see("Corp_JWT_Users")
        await user.should_see("Partner_OIDC_SSO_v2")
        await user.should_see("Internal_mTLS_Gateway")

        # Navigating to another section resets the search box cleanly
        search_inp.set_value("jwt")
        await user.should_see("Available Entries (1/3)")
        user.find(kind=ui.button, content="Output Profiles").click()
        await user.should_see("Available Entries (1)")
        await user.should_see("Staging NIM Output")
        out_search_inp = next(
            inp for inp in saved_panel.descendants() if isinstance(inp, ui.input) and "nd-entries-search" in inp._classes
        )
        assert out_search_inp.value == ""
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_njs_profile_authoring_and_hooks_in_rplb_and_apigw(
    fake_store: RedisStore,
    tmp_path: Path,
) -> None:
    """Verify authoring NGINX JavaScript profiles, resizable editor, njs CLI checker, and hooks in RP/LB and API Gateway."""
    mock_bin = _write_mock_njs_bin(tmp_path)
    njs_settings = Settings(
        redis_host="fake-redis",
        redis_port=6379,
        redis_key_prefix=fake_store.settings.redis_key_prefix,
        dapi_base_url="http://localhost:5000",
        njs_bin=mock_bin,
    )
    store_with_njs = RedisStore(settings=njs_settings, client=fake_store.client)

    async with user_simulation() as user:
        mount_spa_page(store_with_njs)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # 1. Create an NGINX JavaScript profile via the SPA, verify vertically resizable code box & Check with njs CLI
        user.find(kind=ui.button, content="NGINX JavaScript").click()
        _click_sidebar_add(user, saved_panel)
        await user.should_see("NGINX JavaScript (njs) Profiles")
        await user.should_see("Debug & Troubleshoot with njs CLI")

        resizable_boxes = [
            el for el in main_editor.descendants() if "nd-code-box-resizable" in getattr(el, "_classes", [])
        ]
        assert len(resizable_boxes) == 1
        assert "h-52" not in resizable_boxes[0]._classes

        njs_name_inp = next(
            inp for inp in user.find(ui.input).elements if inp._props.get("label") == "njs Profile Name * (alphanumeric, '-', '_')"
        )
        njs_name_inp.set_value("njs_custom_handlers")
        user.find(kind=ui.button, content="Save Profile to Redis").click()
        await user.should_see("Update Profile in Redis")
        assert len(store_with_njs.list_profiles("njs")) == 1

        # Run standalone njs CLI check + expression evaluation on the created JavaScript profile
        expr_inp = next(
            inp
            for inp in user.find(ui.input).elements
            if inp._props.get("label") == "Test Expression (optional, 'mod' = default export)"
        )
        expr_inp.set_value("mod.njsSetVariable({ uri: '/debug-check' })")
        user.find(kind=ui.button, content="Check with njs CLI").click()
        await user.should_see("njs Check Passed")
        await user.should_see("njs 0.8.9")
        await user.should_see("njsSetVariable")
        await user.should_see("njsSetContent")
        await user.should_see("Variable_set_by_javascript - URI /debug-check")

        # Introduce a syntax error and verify Check with njs CLI reports failure details cleanly
        js_cm = next(
            cm
            for box in main_editor.descendants()
            if "nd-code-box-resizable" in getattr(box, "_classes", [])
            for cm in box.descendants()
            if isinstance(cm, ui.codemirror)
        )
        js_cm.set_value("function broken(r) {\n  SYNTAX_ERROR_HERE\n")
        user.find(kind=ui.button, content="Check with njs CLI").click()
        await user.should_see("njs Check Failed")
        await user.should_see("SyntaxError")

        # 2. Attach HTTP, Server, and Location njs hooks in Reverse Proxy / LB builder
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        _click_sidebar_add(user, saved_panel)
        await user.should_see("3. Global HTTP NGINX JavaScript (njs) Hooks")

        user.find(kind=ui.button, content="Add HTTP Hook").click()
        srv_njs_exp = next(
            el for el in user.find(ui.expansion).elements
            if el._props.get("label") == "Server NGINX JavaScript (njs) Hooks (js_set, js_preload_object)"
        )
        srv_njs_exp.open()
        user.find(kind=ui.button, content="Add Server Hook").click()

        loc_adv_exp = next(
            el for el in user.find(ui.expansion).elements
            if "Active Health Check" in str(el._props.get("label") or "")
        )
        loc_adv_exp.open()
        user.find(kind=ui.button, content="Add Location Hook").click()

        # Switch location hook type to js_body_filter and set buffer_type = 'string'
        loc_hook_type_sel = next(
            s for s in loc_adv_exp.descendants()
            if isinstance(s, ui.select) and s._props.get("label") == "njs Hook Type *"
        )
        loc_hook_type_sel.set_value("js_body_filter")
        buf_sel = next(
            s for s in loc_adv_exp.descendants()
            if isinstance(s, ui.select) and s._props.get("label") == "Body Filter Buffer Type"
        )
        buf_sel.set_value("string")

        rp_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        rp_name_inp.set_value("NJS Powered Reverse Proxy")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")

        saved_rp = fake_store.list_deployments("reverse_proxy")
        assert len(saved_rp) == 1
        http_decl = saved_rp[0]["declaration"]["http"]
        assert http_decl["njs_profiles"][0]["name"] == "njs_custom_handlers"
        assert http_decl["njs"][0]["hook"]["type"] == "js_set"
        assert http_decl["servers"][0]["njs"][0]["hook"]["type"] == "js_set"
        assert http_decl["servers"][0]["locations"][0]["njs"][0]["hook"] == {
            "type": "js_body_filter",
            "js_body_filter": {"buffer_type": "string"},
        }

        # 3. Attach njs hooks in API Gateway builder
        user.find(kind=ui.button, content="API Gateway").click()
        _click_sidebar_add(user, saved_panel)
        agw_njs_exp = next(
            el for el in user.find(ui.expansion).elements
            if el._props.get("label") == "NGINX JavaScript (njs) Custom Hooks"
        )
        assert agw_njs_exp.value is False
        agw_njs_exp.open()
        assert agw_njs_exp.value is True
        user.find(kind=ui.button, content="Add Location Hook").click()
        assert agw_njs_exp.value is True

        agw_name_inp = next(inp for inp in user.find(ui.input).elements if inp._props.get("label") == "Deployment Name *")
        agw_name_inp.set_value("NJS Powered API Gateway")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        saved_agw = fake_store.list_deployments("api_gateway")
        assert len(saved_agw) == 1
        assert saved_agw[0]["declaration"]["http"]["njs_profiles"][0]["name"] == "njs_custom_handlers"
        assert saved_agw[0]["declaration"]["http"]["servers"][0]["locations"][0]["njs"][0]["hook"]["type"] == "js_content"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_multi_select_and_mass_deletion_across_all_sections_and_no_validity_ui(fake_store: RedisStore) -> None:
    """Verify valid/invalid UI management is completely removed and individual multi-select checkboxes +
    mass deletion work across Output Profiles, NGINX Licenses, Profiles, Deployments, Full Composers, and GitHub Source of Truth."""
    from app.builder import (
        build_api_gateway_declaration,
        build_reverse_proxy_declaration,
        build_stream_declaration,
    )
    from app.ui.apigw_view import default_apigw_state
    from app.ui.rplb_view import default_rplb_state
    from app.ui.stream_view import default_stream_state

    # Seed 3 entries in each of the 6 object families
    out1 = fake_store.save_output(
        name="Out Alpha",
        output_data={"type": "nms", "nms": {"url": "https://nim1.example.com", "instancegroup": "ig1"}},
    )
    out2 = fake_store.save_output(
        name="Out Beta",
        output_data={"type": "nms", "nms": {"url": "https://nim2.example.com", "instancegroup": "ig2"}},
    )
    out3 = fake_store.save_output(
        name="Out Gamma",
        output_data={"type": "nms", "nms": {"url": "https://nim3.example.com", "instancegroup": "ig3"}},
    )

    sample_jwt = build_sample_nginx_license_jwt(f5_sat=1893456000)
    lic1 = fake_store.save_license(name="Lic One", data={"endpoint": "product.connect.nginx.com", "token": sample_jwt})
    lic2 = fake_store.save_license(name="Lic Two", data={"endpoint": "product.connect.nginx.com", "token": sample_jwt})
    lic3 = fake_store.save_license(name="Lic Three", data={"endpoint": "product.connect.nginx.com", "token": sample_jwt})

    rl1 = fake_store.save_profile(
        category="rate_limit",
        name="rl_batch_1",
        data={"name": "rl_batch_1", "key": "$binary_remote_addr", "size": "10m", "rate": "10r/s"},
    )
    rl2 = fake_store.save_profile(
        category="rate_limit",
        name="rl_batch_2",
        data={"name": "rl_batch_2", "key": "$binary_remote_addr", "size": "10m", "rate": "20r/s"},
    )
    rl_keep = fake_store.save_profile(
        category="rate_limit",
        name="rl_keep_prod",
        data={"name": "rl_keep_prod", "key": "$binary_remote_addr", "size": "10m", "rate": "100r/s"},
    )

    agw_decl = build_api_gateway_declaration(default_apigw_state(), fake_store)
    agw1 = fake_store.save_deployment("AGW 1", "api_gateway", agw_decl, ui_state=default_apigw_state())
    agw2 = fake_store.save_deployment("AGW 2", "api_gateway", agw_decl, ui_state=default_apigw_state())

    rp_decl = build_reverse_proxy_declaration(default_rplb_state(), fake_store)
    rp1 = fake_store.save_deployment("RP 1", "reverse_proxy", rp_decl, ui_state=default_rplb_state())
    rp2 = fake_store.save_deployment("RP 2", "reverse_proxy", rp_decl, ui_state=default_rplb_state())
    rp3 = fake_store.save_deployment("RP 3", "reverse_proxy", rp_decl, ui_state=default_rplb_state())

    st_decl = build_stream_declaration(default_stream_state(), fake_store)
    st1 = fake_store.save_deployment("Stream 1", "stream", st_decl, ui_state=default_stream_state())
    st2 = fake_store.save_deployment("Stream 2", "stream", st_decl, ui_state=default_stream_state())

    comp1 = fake_store.save_composition("Comp 1", output_id=out1["id"], deployment_id=agw1["id"], license_id=lic1["id"])
    comp2 = fake_store.save_composition("Comp 2", output_id=out2["id"], deployment_id=rp1["id"])
    comp3 = fake_store.save_composition("Comp 3", output_id=out3["id"], deployment_id=st1["id"])

    gh1 = fake_store.save_github_profile("GH 1", "org1", "repo1", enabled=False)
    gh2 = fake_store.save_github_profile("GH 2", "org2", "repo2", enabled=False)
    gh3 = fake_store.save_github_profile("GH 3", "org3", "repo3", enabled=False)

    def _checkbox_for_entry(panel: Any, title: str) -> ui.checkbox:
        for row in panel.descendants():
            if isinstance(row, ui.row) and "nd-saved-item" in row._classes:
                labels = [c.text for c in row.descendants() if isinstance(c, ui.label)]
                if title in labels:
                    return next(
                        cb for cb in row.descendants() if isinstance(cb, ui.checkbox) and "nd-entry-select-checkbox" in cb._classes
                    )
        raise AssertionError(f"Entry '{title}' not found in Available Entries")

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        left_drawer = next(iter(user.find(ui.left_drawer).elements))
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # Verify NO left-menu invalid badges exist anywhere
        assert not any("nd-nav-invalid-badge" in getattr(el, "_classes", []) for el in left_drawer.descendants())

        # 1. Output Profiles: individually select 2 of 3 entries -> Cancel -> Confirm Mass Deletion
        await user.should_see("Available Entries (3)")
        _checkbox_for_entry(saved_panel, "Out Alpha").set_value(True)
        _checkbox_for_entry(saved_panel, "Out Beta").set_value(True)
        # Selecting checkboxes must NOT open the right-hand editor
        _assert_right_editor_empty(main_editor)
        await user.should_see("2 selected")
        mass_del_btn = next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)
        UserInteraction(user, {mass_del_btn}, ui.button).click()
        await user.should_see("Confirm Mass Deletion")
        cancel_btn = next(b for b in user.find(ui.button).elements if "nd-cancel-mass-delete-btn" in b._classes)
        UserInteraction(user, {cancel_btn}, ui.button).click()
        assert len(fake_store.list_outputs()) == 3

        mass_del_btn = next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)
        UserInteraction(user, {mass_del_btn}, ui.button).click()
        confirm_btn = next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)
        UserInteraction(user, {confirm_btn}, ui.button).click()
        assert [o["id"] for o in fake_store.list_outputs()] == [out3["id"]]
        await user.should_see("Available Entries (1)")

        # 2. NGINX Licenses: open 'Lic One' in editor, then select 'Lic One' & 'Lic Two' -> mass delete closes editor!
        user.find(kind=ui.button, content="NGINX Licenses").click()
        await user.should_see("Available Entries (3)")
        lic1_edit = next(
            b
            for r in saved_panel.descendants()
            if isinstance(r, ui.row)
            and "nd-saved-item" in r._classes
            and any(isinstance(l, ui.label) and l.text == "Lic One" for l in r.descendants())
            for b in r.descendants()
            if isinstance(b, ui.button) and b._props.get("icon") == "edit"
        )
        UserInteraction(user, {lic1_edit}, ui.button).click()
        await user.should_see("Edit NGINX License")
        _checkbox_for_entry(saved_panel, "Lic One").set_value(True)
        _checkbox_for_entry(saved_panel, "Lic Two").set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [l["id"] for l in fake_store.list_licenses()] == [lic3["id"]]
        _assert_right_editor_empty(main_editor)

        # 3. Profiles (Rate Limiting): filter by 'batch' -> Select all visible (2 of 3) -> mass delete keeps 'rl_keep_prod'!
        user.find(kind=ui.button, content="Rate Limiting").click()
        await user.should_see("Available Entries (3)")
        search_inp = next(inp for inp in saved_panel.descendants() if isinstance(inp, ui.input) and "nd-entries-search" in inp._classes)
        search_inp.set_value("batch")
        await user.should_see("Available Entries (2/3)")
        sel_all_cb = next(
            cb for cb in saved_panel.descendants() if isinstance(cb, ui.checkbox) and "nd-select-all-checkbox" in cb._classes
        )
        sel_all_cb.set_value(True)
        await user.should_see("2 selected")
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [p["id"] for p in fake_store.list_profiles("rate_limit")] == [rl_keep["id"]]

        # 4. Deployments (Reverse Proxy / LB, API Gateway, Stream): verify NO valid/invalid filter, test Clear Selection + Mass Delete
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("Available Entries (3)")
        assert not any(isinstance(s, ui.select) and "nd-entries-filter-select" in s._classes for s in saved_panel.descendants())
        _checkbox_for_entry(saved_panel, "RP 1").set_value(True)
        clear_sel_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-clear-selection-btn" in b._classes
        )
        UserInteraction(user, {clear_sel_btn}, ui.button).click()
        await user.should_see("Select entries")
        _checkbox_for_entry(saved_panel, "RP 1").set_value(True)
        _checkbox_for_entry(saved_panel, "RP 2").set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [d["id"] for d in fake_store.list_deployments("reverse_proxy")] == [rp3["id"]]

        user.find(kind=ui.button, content="API Gateway").click()
        assert not any(isinstance(s, ui.select) and "nd-entries-filter-select" in s._classes for s in saved_panel.descendants())
        next(
            cb for cb in saved_panel.descendants() if isinstance(cb, ui.checkbox) and "nd-select-all-checkbox" in cb._classes
        ).set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert fake_store.list_deployments("api_gateway") == []

        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
        _checkbox_for_entry(saved_panel, "Stream 1").set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [d["id"] for d in fake_store.list_deployments("stream")] == [st2["id"]]

        # 5. Saved & Full Composer: verify NO valid/invalid filter or invalid icons + mass delete 2 of 3 composers
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        await user.should_see("Available Entries (3)")
        assert not any(isinstance(s, ui.select) and "nd-entries-filter-select" in s._classes for s in saved_panel.descendants())
        assert not any("nd-entry-invalid-icon" in getattr(el, "_classes", []) for el in saved_panel.descendants())
        _checkbox_for_entry(saved_panel, "Comp 1").set_value(True)
        _checkbox_for_entry(saved_panel, "Comp 2").set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [c["id"] for c in fake_store.list_compositions()] == [comp3["id"]]

        # 6. Source of Truth -> GitHub: select 2 of 3 GitHub profiles and mass delete
        user.find(kind=ui.button, content="GitHub").click()
        await user.should_see("Available Entries (3)")
        _checkbox_for_entry(saved_panel, "GH 1").set_value(True)
        _checkbox_for_entry(saved_panel, "GH 3").set_value(True)
        UserInteraction(
            user,
            {next(b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        UserInteraction(
            user,
            {next(b for b in user.find(ui.button).elements if "nd-confirm-mass-delete-btn" in b._classes)},
            ui.button,
        ).click()
        assert [g["id"] for g in fake_store.list_github_profiles()] == [gh2["id"]]
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_entry_cloning_with_incrementing_clone_numbers_across_views(fake_store: RedisStore) -> None:
    """Verify clicking the clone icon opens the edit panel with '(clone #)' incrementing on repeated clicks."""
    from app.builder import build_reverse_proxy_declaration
    from app.ui.rplb_view import default_rplb_state

    out_rec = fake_store.save_output(
        name="NIM Primary",
        output_data={"type": "nms", "nms": {"url": "https://nim.example.com", "instancegroup": "ig-main"}},
    )
    fake_store.save_profile(
        category="rate_limit",
        name="rl_core",
        data={"name": "rl_core", "key": "$binary_remote_addr", "size": "10m", "rate": "40r/s"},
    )
    rp_s = default_rplb_state()
    rp_dep = fake_store.save_deployment(
        name="Edge LB",
        use_case="reverse_proxy",
        declaration=build_reverse_proxy_declaration(rp_s, fake_store),
        ui_state=rp_s,
    )
    fake_store.save_composition(
        name="Edge Full Bundle",
        output_id=out_rec["id"],
        deployment_id=rp_dep["id"],
    )

    def _click_clone_for(user_ctx: Any, panel: Any, entry_title: str) -> None:
        for row in panel.descendants():
            if "nd-saved-item" in getattr(row, "_classes", []):
                labels = [c.text for c in row.descendants() if isinstance(c, ui.label)]
                if entry_title in labels:
                    clone_btn = next(
                        b
                        for b in row.descendants()
                        if isinstance(b, ui.button) and b._props.get("icon") == "control_point_duplicate"
                    )
                    UserInteraction(user_ctx, {clone_btn}, ui.button).click()
                    return
        raise AssertionError(f"Clone button not found for '{entry_title}'")

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # 1. Output Profiles: repeatedly click clone -> (clone 1), (clone 2), (clone 3), then save
        _assert_right_editor_empty(main_editor)
        _click_clone_for(user, saved_panel, "NIM Primary")
        await user.should_see("Create Output Profile")
        out_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Profile Name *")
        assert out_inp.value == "NIM Primary (clone 1)"

        _click_clone_for(user, saved_panel, "NIM Primary")
        out_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Profile Name *")
        assert out_inp.value == "NIM Primary (clone 2)"

        _click_clone_for(user, saved_panel, "NIM Primary")
        out_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Profile Name *")
        assert out_inp.value == "NIM Primary (clone 3)"
        user.find(kind=ui.button, content="Save Output Profile to Redis").click()
        assert len(fake_store.list_outputs()) == 2
        assert {o["name"] for o in fake_store.list_outputs()} == {"NIM Primary", "NIM Primary (clone 3)"}

        # 2. Reusable Profiles (Rate Limiting): repeated clone clicks -> 'rl_core (clone 1)', 'rl_core (clone 2)'
        user.find(kind=ui.button, content="Rate Limiting").click()
        _click_clone_for(user, saved_panel, "rl_core")
        await user.should_see("Create Profile")
        rl_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Rate Limit Zone Name *")
        assert rl_inp.value == "rl_core (clone 1)"

        _click_clone_for(user, saved_panel, "rl_core")
        rl_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Rate Limit Zone Name *")
        assert rl_inp.value == "rl_core (clone 2)"

        # 3. Deployments (Reverse Proxy / LB): repeated clone clicks + save new cloned deployment
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        _click_clone_for(user, saved_panel, "Edge LB")
        rp_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Deployment Name *")
        assert rp_inp.value == "Edge LB (clone 1)"

        _click_clone_for(user, saved_panel, "Edge LB")
        rp_inp = next(inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Deployment Name *")
        assert rp_inp.value == "Edge LB (clone 2)"
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        assert {d["name"] for d in fake_store.list_deployments("reverse_proxy")} == {"Edge LB", "Edge LB (clone 2)"}

        # 4. Saved & Full Composer: repeated clone clicks + save new cloned composer
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        _click_clone_for(user, saved_panel, "Edge Full Bundle")
        comp_inp = next(
            inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Profile / Composer Name *"
        )
        assert comp_inp.value == "Edge Full Bundle (clone 1)"

        _click_clone_for(user, saved_panel, "Edge Full Bundle")
        comp_inp = next(
            inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Profile / Composer Name *"
        )
        assert comp_inp.value == "Edge Full Bundle (clone 2)"
        user.find(kind=ui.button, content="Save Composer to Redis").click()
        assert {c["name"] for c in fake_store.list_compositions()} == {"Edge Full Bundle", "Edge Full Bundle (clone 2)"}
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_deployment_layout_graph_and_below_graph_profile_navigation(fake_store: RedisStore) -> None:
    """Verify opening the interactive Mermaid-like Layout Graph from Available Entries, verifying root=deployment
    and leaves=referenced profiles, and editing included profiles + deployment below while keeping the graph open."""
    from app.builder import build_api_gateway_declaration
    from app.ui.apigw_view import default_apigw_state
    from app.ui.deployment_graph import extract_deployment_graph_model
    from app.ui.profiles_view import SAMPLE_WAF_POLICY_JSON

    jwt_prof = fake_store.save_profile(
        category="authentication",
        name="corp_jwt_graph",
        subtype="client",
        data={"name": "corp_jwt_graph", "type": "jwt", "jwt": {"realm": "Corp", "key": "https://idp.example.com/jwks.json"}},
    )
    rl_prof = fake_store.save_profile(
        category="rate_limit",
        name="rl_graph_50",
        description="Burst limit for petstore API",
        data={"name": "rl_graph_50", "key": "$binary_remote_addr", "size": "10m", "rate": "50r/s"},
    )
    fake_store.save_profile(
        category="waf",
        name="waf_graph_strict",
        subtype="policy",
        data={
            "type": "app_protect",
            "name": "waf_graph_strict",
            "active_tag": "v1",
            "versions": [
                {
                    "tag": "v1",
                    "displayName": "v1",
                    "contents": {"content": "eyJwb2xpY3kiOnt9fQ=="},
                }
            ],
        },
    )

    agw_s = default_apigw_state()
    agw_s["authentication"] = {"client_profiles": ["corp_jwt_graph"], "enforce_on_paths": True, "paths": ["/pets"]}
    agw_s["rate_limit_rules"] = [
        {"profile": "rl_graph_50", "httpcode": 429, "burst": 5, "delay": 0, "enforce_on_paths": False, "paths": []}
    ]
    agw_s["location_waf"] = {"enabled": True, "policy": "waf_graph_strict", "log_enabled": False}
    agw_dep = fake_store.save_deployment(
        name="Graph Petstore GW",
        use_case="api_gateway",
        declaration=build_api_gateway_declaration(agw_s, fake_store),
        ui_state=agw_s,
    )

    # Verify Stream (TCP/UDP) DAG displays upstream pools connected via proxy_pass even without upstream profiles
    from app.ui.stream_view import default_stream_state

    st_state = default_stream_state()
    stream_dag = extract_deployment_graph_model("stream", "TCP+UDP Edge", st_state, fake_store)
    stream_titles = {n["title"] for n in stream_dag["nodes"]}
    assert "Upstream: postgres_tcp_pool" in stream_titles
    assert "Upstream: dns_udp_pool" in stream_titles
    assert any(
        e.get("label") == "proxy_pass" and "postgres_tcp_pool" in e["target"]
        for e in stream_dag["edges"]
    )

    # Verify DAG structure mathematically: single root = deployment, all referenced profiles are leaves
    dag = extract_deployment_graph_model("api_gateway", agw_dep["name"], agw_s, fake_store)
    in_deg = {n["id"]: 0 for n in dag["nodes"]}
    out_deg = {n["id"]: 0 for n in dag["nodes"]}
    for edge in dag["edges"]:
        out_deg[edge["source"]] += 1
        in_deg[edge["target"]] += 1
    roots = [n for n in dag["nodes"] if in_deg[n["id"]] == 0]
    prof_nodes = [n for n in dag["nodes"] if n["kind"] == "profile"]
    assert len(roots) == 1 and roots[0]["id"] == "root:deployment" and roots[0]["title"] == "Graph Petstore GW"
    assert {pn["title"] for pn in prof_nodes} == {"corp_jwt_graph", "rl_graph_50", "waf_graph_strict"}
    assert all(out_deg[pn["id"]] == 0 for pn in prof_nodes)
    assert "Upstream: backend" in {n["title"] for n in dag["nodes"]}

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        user.find(kind=ui.button, content="API Gateway").click()
        await user.should_see("Graph Petstore GW")

        # Click the Layout Graph icon ('account_tree') in Available Entries
        graph_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "account_tree"
        )
        UserInteraction(user, {graph_btn}, ui.button).click()
        await user.should_see("Deployment Layout: Graph Petstore GW")
        await user.should_see("3 Profile Leaves")
        # Non-empty profile description is rendered inside the graph box
        await user.should_see("Burst limit for petstore API")

        # Horizontal splitter separates upper graph card and lower edit panel
        splitter_el = next(
            el for el in main_editor.descendants() if isinstance(el, ui.splitter) and "nd-graph-splitter" in el._classes
        )
        assert splitter_el._props.get("horizontal") is True

        vp = next(el for el in main_editor.descendants() if "nd-graph-viewport" in getattr(el, "_classes", []))
        assert vp._props.get("data-layout-dir") == "lr"
        graph_nodes = [el for el in vp.descendants() if "nd-graph-node" in getattr(el, "_classes", [])]
        assert len(graph_nodes) == len(dag["nodes"])

        # Simulate dragging corp_jwt_graph to custom coordinates (512, 248) -> must NOT snap back on node click or save
        jwt_node_el = next(
            el for el in graph_nodes if jwt_prof["id"] in str(el._props.get("data-node-id") or "")
        )
        jwt_nid = str(jwt_node_el._props["data-node-id"])
        for lst in vp._event_listeners.values():
            if lst.type == "nd_node_moved":
                from types import SimpleNamespace

                lst.handler(SimpleNamespace(args={"id": jwt_nid, "x": 512, "y": 248}))
        assert jwt_node_el._style.get("left") == "512px"
        assert jwt_node_el._style.get("top") == "248px"

        # Select the 'rl_graph_50' profile leaf node directly in the graph -> below-graph profile editor opens!
        rl_node_el = next(
            el for el in graph_nodes if rl_prof["id"] in str(el._props.get("data-node-id") or "")
        )
        UserInteraction(user, {rl_node_el}, ui.element).trigger("click")
        await user.should_see("Quick Navigate Deployment & Included Profiles:")
        await user.should_see("Edit Profile")
        # Verify dragged node stayed at (512, 248) after clicking another node!
        assert jwt_node_el._style.get("left") == "512px"
        assert jwt_node_el._style.get("top") == "248px"

        # Graph stays open above while we rename rl_graph_50 -> rl_graph_renamed AND update rate -> cascades to deployment!
        assert any("nd-graph-viewport" in getattr(el, "_classes", []) for el in main_editor.descendants())
        prof_name_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Rate Limit Zone Name *"
        )
        rate_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Permitted Rate (e.g. 100r/s or 60r/m)"
        )
        assert rate_inp.value == "50r/s"
        prof_name_inp.set_value("rl_graph_renamed")
        rate_inp.set_value("125r/s")
        user.find(kind=ui.button, content="Update Profile in Redis").click()
        assert fake_store.get_profile("rate_limit", rl_prof["id"])["name"] == "rl_graph_renamed"
        assert fake_store.get_profile("rate_limit", rl_prof["id"])["data"]["rate"] == "125r/s"
        # Deployment ui_state keeps rl_prof["id"] UUID while compiled declaration reflects rl_graph_renamed AND re-rendered graph kept dragged coordinates!
        updated_dep = fake_store.get_deployment(agw_dep["id"])
        assert updated_dep["ui_state"]["rate_limit_rules"][0]["profile"] == rl_prof["id"]
        assert updated_dep["declaration"]["http"]["rate_limit"][0]["name"] == "rl_graph_renamed"
        vp_after_save = next(el for el in main_editor.descendants() if "nd-graph-viewport" in getattr(el, "_classes", []))
        jwt_after_save = next(
            el
            for el in vp_after_save.descendants()
            if "nd-graph-node" in getattr(el, "_classes", []) and str(el._props.get("data-node-id")) == jwt_nid
        )
        assert jwt_after_save._style.get("left") == "512px"
        assert jwt_after_save._style.get("top") == "248px"

        # Quick-navigate from rl_graph_renamed to another included profile ('Auth: corp_jwt_graph') while keeping graph open
        user.find(kind=ui.button, content="Auth: corp_jwt_graph").click()
        jwt_name_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Profile Name * (alphanumeric, '-', '_')"
        )
        assert jwt_name_inp.value == "corp_jwt_graph"
        assert any("nd-graph-viewport" in getattr(el, "_classes", []) for el in main_editor.descendants())

        # Quick-navigate to the root Deployment ('Deployment: Graph Petstore GW') below the graph
        user.find(kind=ui.button, content="Deployment: Graph Petstore GW").click()
        await user.should_see("Edit API Gateway Deployment: Graph Petstore GW")
        assert any("nd-graph-viewport" in getattr(el, "_classes", []) for el in main_editor.descendants())

        # Switch graph layout direction from Horizontal (swap_horiz) to Vertical (swap_vert)
        horiz_btn = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and b.text == "Horizontal"
        )
        vert_btn = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and b.text == "Vertical"
        )
        assert horiz_btn._props.get("icon") == "swap_horiz"
        assert vert_btn._props.get("icon") == "swap_vert"
        UserInteraction(user, {vert_btn}, ui.button).click()
        vp_tb = next(el for el in main_editor.descendants() if "nd-graph-viewport" in getattr(el, "_classes", []))
        assert vp_tb._props.get("data-layout-dir") == "tb"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_cascade_renames_and_tls_certificate_x509_inspection_and_expiry_icons(fake_store: RedisStore) -> None:
    """Verify:
    1. Renaming a profile directly in Profiles cascades to all referencing Deployments.
    2. Renaming a deployment cascades to all referencing Saved & Full Composers.
    3. Pasting PEM certificates in Profiles -> TLS displays X.509 info (CN, DN, Validity, SANs) and renders
       yellow exclamation ('error') for <=15d expiry and red cross ('cancel') for expired certificates in both
       Available Entries and beside the green badge in the left-hand menu."""
    from datetime import datetime, timedelta, timezone

    from app.builder import build_reverse_proxy_declaration
    from app.cert_inspector import build_synthetic_pem_certificate
    from app.ui.rplb_view import default_rplb_state

    out_rec = fake_store.save_output(
        name="Edge NIM Target",
        output_data={"type": "nms", "nms": {"url": "https://nim.example.com", "instancegroup": "ig-edge"}},
    )
    rl_rec = fake_store.save_profile(
        category="rate_limit",
        name="rl_menu_orig",
        data={"name": "rl_menu_orig", "key": "$binary_remote_addr", "size": "10m", "rate": "40r/s"},
    )
    rp_state = default_rplb_state()
    rp_state["http_servers"][0]["locations"][0]["rate_limit_profile"] = "rl_menu_orig"
    dep_rec = fake_store.save_deployment(
        name="RPLB Orig Name",
        use_case="reverse_proxy",
        declaration=build_reverse_proxy_declaration(rp_state, fake_store),
        ui_state=rp_state,
    )
    comp_rec = fake_store.save_composition(
        name="Prod Full Composer",
        output_id=out_rec["id"],
        deployment_id=dep_rec["id"],
    )

    now = datetime.now(timezone.utc)
    pem_valid = build_synthetic_pem_certificate(
        common_name="valid.edge.example.com",
        organization="F5 Labs",
        not_before=now - timedelta(days=10),
        not_after=now + timedelta(days=180),
        dns_sans=["valid.edge.example.com"],
    )
    pem_expiring = build_synthetic_pem_certificate(
        common_name="soon.edge.example.com",
        organization="F5 Labs",
        not_before=now - timedelta(days=30),
        not_after=now + timedelta(days=7),
        dns_sans=["soon.edge.example.com"],
    )
    pem_expired = build_synthetic_pem_certificate(
        common_name="expired.edge.example.com",
        organization="F5 Labs",
        not_before=now - timedelta(days=120),
        not_after=now - timedelta(days=3),
        dns_sans=["expired.edge.example.com"],
    )

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # 1. Rename rl_menu_orig -> rl_menu_cascaded via Profiles -> Rate Limiting
        user.find(kind=ui.button, content="Rate Limiting").click()
        await user.should_see("rl_menu_orig")
        rl_row = next(
            r
            for r in saved_panel.descendants()
            if isinstance(r, ui.row)
            and "nd-saved-item" in r._classes
            and any(isinstance(l, ui.label) and l.text == "rl_menu_orig" for l in r.descendants())
        )
        rl_edit_btn = next(
            b for b in rl_row.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
        )
        UserInteraction(user, {rl_edit_btn}, ui.button).click()
        zn_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Rate Limit Zone Name *"
        )
        zn_inp.set_value("rl_menu_cascaded")
        user.find(kind=ui.button, content="Update Profile in Redis").click()
        dep_after_prof = fake_store.get_deployment(dep_rec["id"])
        assert (
            dep_after_prof["ui_state"]["http_servers"][0]["locations"][0]["rate_limit_profile"] == rl_rec["id"]
        )
        assert dep_after_prof["declaration"]["http"]["rate_limit"][0]["name"] == "rl_menu_cascaded"

        # 2. Rename deployment 'RPLB Orig Name' -> 'RPLB Cascaded Name' and verify Full Composer resolves updated name via UUID
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("RPLB Orig Name")
        dep_row = next(
            r
            for r in saved_panel.descendants()
            if isinstance(r, ui.row)
            and "nd-saved-item" in r._classes
            and any(isinstance(l, ui.label) and l.text == "RPLB Orig Name" for l in r.descendants())
        )
        dep_edit_btn = next(
            b for b in dep_row.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
        )
        UserInteraction(user, {dep_edit_btn}, ui.button).click()
        dep_name_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Deployment Name *"
        )
        dep_name_inp.set_value("RPLB Cascaded Name")
        user.find(kind=ui.button, content="Update Deployment").click()
        assert fake_store.get_composition(comp_rec["id"])["deployment_id"] == dep_rec["id"]
        assert "deployment_name" not in fake_store.get_composition(comp_rec["id"])

        user.find(kind=ui.button, content="Saved & Full Composer").click()
        await user.should_see("Edge NIM Target → RPLB Cascaded Name")

        # 3. Navigate to Profiles -> TLS: initially neither expired nor expiring nav icons are visible
        tls_nav_btn = next(b for b in user.find(ui.button).elements if b.text == "TLS")
        tls_exp_nav = next(
            el for el in tls_nav_btn.descendants() if isinstance(el, ui.icon) and "nd-nav-tls-expired-icon" in el._classes
        )
        tls_soon_nav = next(
            el for el in tls_nav_btn.descendants() if isinstance(el, ui.icon) and "nd-nav-tls-expiring-icon" in el._classes
        )
        assert tls_exp_nav.visible is False
        assert tls_soon_nav.visible is False

        user.find(kind=ui.button, content="TLS").click()

        async def _create_cert_via_ui(cert_name: str, pem_text: str, expected_cn: str) -> None:
            _click_sidebar_add(user, saved_panel)
            await user.should_see("X.509 Certificate Information")
            c_inp = next(
                inp
                for inp in main_editor.descendants()
                if isinstance(inp, ui.input)
                and inp._props.get("label") == "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)"
            )
            pem_ta = next(
                ta
                for ta in main_editor.descendants()
                if isinstance(ta, ui.textarea) and ta._props.get("label") == "PEM Certificate / Private Key *"
            )
            c_inp.set_value(cert_name)
            pem_ta.set_value(pem_text)
            await user.should_see(expected_cn)
            await user.should_see("O=F5 Labs")
            user.find(kind=ui.button, content="Save Profile to Redis").click()

        await _create_cert_via_ui("cert_ok", pem_valid, "valid.edge.example.com")
        assert tls_exp_nav.visible is False
        assert tls_soon_nav.visible is False

        await _create_cert_via_ui("cert_soon_7d", pem_expiring, "soon.edge.example.com")
        assert tls_soon_nav.visible is True
        assert tls_exp_nav.visible is False

        await _create_cert_via_ui("cert_expired_3d", pem_expired, "expired.edge.example.com")
        assert tls_soon_nav.visible is True
        assert tls_exp_nav.visible is True

        # Verify Available Entries icons in Profiles -> TLS:
        # - cert_ok has no warning/cross icon
        # - cert_soon_7d has yellow exclamation ('error')
        # - cert_expired_3d has red cross ('cancel')
        def _row_icons_for(entry_title: str) -> list[str]:
            row = next(
                r
                for r in saved_panel.descendants()
                if isinstance(r, ui.row)
                and "nd-saved-item" in r._classes
                and any(isinstance(l, ui.label) and l.text == entry_title for l in r.descendants())
            )
            return [ic._props.get("name", "") for ic in row.descendants() if isinstance(ic, ui.icon)]

        assert _row_icons_for("cert_ok") == []
        assert _row_icons_for("cert_soon_7d") == ["error"]
        assert _row_icons_for("cert_expired_3d") == ["cancel"]
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_graph_pan_persistence_non_overlapping_layout_and_tls_validation_and_filter(
    fake_store: RedisStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify:
    1. Deployment Layout Graph preserves pan/zoom (tx, ty, scale) across node clicks and profile edits, and
       computes zero-overlap, crossing-minimized layouts across multi-layer deployments in both LR and TB.
    2. Profiles -> TLS flags invalid pasted or Source-of-Truth fetched certificates and private keys as
       Invalid / Errored, disables the Save button, and blocks saving to Redis.
    3. Profiles -> TLS -> Available Entries provides 'All entries' / 'Certificates only' / 'Keys only' filter."""
    from types import SimpleNamespace

    from app.builder import build_reverse_proxy_declaration, validate_reusable_profile
    from app.cert_inspector import build_synthetic_pem_certificate, build_synthetic_pem_private_key
    from app.ui import profiles_view
    from app.ui.deployment_graph import compute_graph_layout, extract_deployment_graph_model
    from app.ui.rplb_view import default_rplb_state

    cert_pem = build_synthetic_pem_certificate(common_name="tls.edge.example.com")
    key_pem = build_synthetic_pem_private_key("tls.edge.example.com")

    _, cert_sub, cert_clean = validate_reusable_profile(
        "certificates",
        "certificate",
        {"type": "certificate", "name": "edge_tls_cert", "contents": cert_pem},
    )
    fake_store.save_profile("certificates", "edge_tls_cert", cert_clean, subtype=cert_sub)

    _, key_sub, key_clean = validate_reusable_profile(
        "certificates",
        "key",
        {"type": "key", "name": "edge_tls_key", "contents": key_pem},
    )
    fake_store.save_profile("certificates", "edge_tls_key", key_clean, subtype=key_sub)
    rl_rec = fake_store.save_profile(
        "rate_limit",
        "rl_pan_test",
        {"name": "rl_pan_test", "key": "$binary_remote_addr", "size": "10m", "rate": "80r/s"},
    )
    fake_store.save_profile(
        "resolvers",
        "dns_pan_test",
        {"name": "dns_pan_test", "address": "1.1.1.1", "valid": "10s", "ipv4": True, "ipv6": False, "timeout": "10s"},
    )

    rp_s = default_rplb_state()
    rp_s["http_upstreams"][0]["resolver"] = "dns_pan_test"
    rp_s["http_servers"][0]["listen"].update(
        {"tls_enabled": True, "certificate": "edge_tls_cert", "key": "edge_tls_key", "address": "443"}
    )
    rp_s["http_servers"][0]["locations"][0]["rate_limit_profile"] = "rl_pan_test"
    rp_dep = fake_store.save_deployment(
        name="Edge HTTPS LB",
        use_case="reverse_proxy",
        declaration=build_reverse_proxy_declaration(rp_s, fake_store),
        ui_state=rp_s,
    )

    # 1a. Verify zero node bounding-box overlaps in both Horizontal ('lr') and Vertical ('tb') layouts,
    # fast layout execution (< 50ms), and zero MutationObservers in APP_GRAPH_INTERACTION_JS (no browser spin-locks)
    import time
    from app.ui.theme import APP_GRAPH_INTERACTION_JS

    assert "MutationObserver" not in APP_GRAPH_INTERACTION_JS
    t0 = time.perf_counter()
    raw_dag = extract_deployment_graph_model("reverse_proxy", rp_dep["name"], rp_s, fake_store)
    for layout_dir in ("lr", "tb"):
        laid = compute_graph_layout(raw_dag, direction=layout_dir)
        nds = laid["nodes"]
        for i in range(len(nds)):
            for j in range(i + 1, len(nds)):
                a, b = nds[i], nds[j]
                overlap_x = (a["x"] < b["x"] + b["w"] + 8) and (b["x"] < a["x"] + a["w"] + 8)
                overlap_y = (a["y"] < b["y"] + b["h"] + 8) and (b["y"] < a["y"] + a["h"] + 8)
                assert not (overlap_x and overlap_y), f"Nodes {a['id']} and {b['id']} overlap in {layout_dir}"
    assert (time.perf_counter() - t0) < 0.05

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # 1b. Open Reverse Proxy graph, pan/zoom viewport, click a node, and save -> pan/zoom is preserved!
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("Edge HTTPS LB")
        graph_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "account_tree"
        )
        UserInteraction(user, {graph_btn}, ui.button).click()
        await user.should_see("Deployment Layout: Edge HTTPS LB")

        vp = next(el for el in main_editor.descendants() if "nd-graph-viewport" in getattr(el, "_classes", []))
        stage = next(el for el in vp.descendants() if "nd-graph-stage" in getattr(el, "_classes", []))
        for lst in vp._event_listeners.values():
            if lst.type == "nd_viewport_changed":
                lst.handler(SimpleNamespace(args={"scale": 1.35, "tx": -148.5, "ty": 92.25}))

        assert stage._style.get("transform") == "translate(-148.5px,92.25px) scale(1.35)"
        assert vp._props.get("data-init-tx") == "-148.5"
        assert vp._props.get("data-init-ty") == "92.25"

        # Click 'rl_pan_test' node to open config editor below -> stage transform stays at (-148.5, 92.25, 1.35)!
        rl_node = next(
            el
            for el in vp.descendants()
            if "nd-graph-node" in getattr(el, "_classes", [])
            and rl_rec["id"] in str(el._props.get("data-node-id") or "")
        )
        UserInteraction(user, {rl_node}, ui.element).trigger("click")
        await user.should_see("Edit Profile")
        assert stage._style.get("transform") == "translate(-148.5px,92.25px) scale(1.35)"

        # Save a config change on rl_pan_test -> re-rendered canvas ALSO keeps exact pan/zoom (-148.5, 92.25, 1.35)!
        rate_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Permitted Rate (e.g. 100r/s or 60r/m)"
        )
        rate_inp.set_value("120r/s")
        user.find(kind=ui.button, content="Update Profile in Redis").click()
        assert fake_store.get_profile("rate_limit", rl_rec["id"])["data"]["rate"] == "120r/s"
        vp_after = next(el for el in main_editor.descendants() if "nd-graph-viewport" in getattr(el, "_classes", []))
        stage_after = next(el for el in vp_after.descendants() if "nd-graph-stage" in getattr(el, "_classes", []))
        assert stage_after._style.get("transform") == "translate(-148.5px,92.25px) scale(1.35)"

        # 2. Navigate to Profiles -> TLS: verify search filter ('All entries', 'Certificates only', 'Keys only')
        user.find(kind=ui.button, content="TLS").click()
        await user.should_see("edge_tls_cert")
        await user.should_see("edge_tls_key")

        tls_filter_sel = next(
            sel for sel in saved_panel.descendants() if isinstance(sel, ui.select) and "nd-entries-filter-select" in sel._classes
        )
        assert tls_filter_sel.options == {
            "all": "All entries",
            "certificate": "Certificates only",
            "key": "Keys only",
        }

        def _visible_tls_titles() -> list[str]:
            rows = [r for r in saved_panel.descendants() if isinstance(r, ui.row) and "nd-saved-item" in r._classes]
            titles: list[str] = []
            for r in rows:
                lbls = [l.text for l in r.descendants() if isinstance(l, ui.label)]
                if lbls:
                    titles.append(lbls[0])
            return titles

        assert set(_visible_tls_titles()) == {"edge_tls_cert", "edge_tls_key"}
        tls_filter_sel.set_value("certificate")
        assert _visible_tls_titles() == ["edge_tls_cert"]
        tls_filter_sel.set_value("key")
        assert _visible_tls_titles() == ["edge_tls_key"]
        tls_filter_sel.set_value("all")
        assert set(_visible_tls_titles()) == {"edge_tls_cert", "edge_tls_key"}

        # 3a. Pasting an invalid PEM certificate flags profile as Invalid/Errored and blocks saving
        _click_sidebar_add(user, saved_panel)
        c_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input)
            and inp._props.get("label") == "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)"
        )
        pem_ta = next(
            ta
            for ta in main_editor.descendants()
            if isinstance(ta, ui.textarea) and ta._props.get("label") == "PEM Certificate / Private Key *"
        )
        save_btn = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and b.text == "Save Profile to Redis"
        )
        c_inp.set_value("bad_pasted_cert")
        pem_ta.set_value("-----BEGIN CERTIFICATE-----\nnot-valid-der\n-----END CERTIFICATE-----")
        await user.should_see("Invalid / Errored")
        await user.should_see("Invalid TLS Certificate — Profile Errored (Cannot Save)")
        assert save_btn.enabled is False
        assert fake_store.find_profile_by_name("certificates", "bad_pasted_cert") is None

        # 3b. Switch to TLS Private Key and paste an invalid key PEM -> flagged as Invalid/Errored & blocked
        kind_toggle = next(
            t
            for t in main_editor.descendants()
            if isinstance(t, ui.toggle) and t.options == {"certificate": "TLS Certificate", "key": "TLS Private Key"}
        )
        kind_toggle.set_value("key")
        c_inp_k = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input)
            and inp._props.get("label") == "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)"
        )
        pem_ta_k = next(
            ta
            for ta in main_editor.descendants()
            if isinstance(ta, ui.textarea) and ta._props.get("label") == "PEM Certificate / Private Key *"
        )
        save_btn_k = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and b.text == "Save Profile to Redis"
        )
        c_inp_k.set_value("bad_pasted_key")
        pem_ta_k.set_value("-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----")
        await user.should_see("Invalid TLS Private Key — Profile Errored (Cannot Save)")
        assert save_btn_k.enabled is False
        assert fake_store.find_profile_by_name("certificates", "bad_pasted_key") is None

        # 3c. Switch to Source of Truth URL and fetch a non-valid PEM -> flagged as Invalid/Errored & cannot save!
        monkeypatch.setattr(profiles_view, "fetch_sot_text", lambda **kwargs: "not-a-valid-pem-payload")
        src_toggle = next(
            t
            for t in main_editor.descendants()
            if isinstance(t, ui.toggle) and t.options == {"inline": "Paste PEM", "url": "Source of Truth URL"}
        )
        src_toggle.set_value("url")
        c_inp_sot = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input)
            and inp._props.get("label") == "TLS Asset Name * (referenced in HTTPS listener or mTLS profile)"
        )
        c_inp_sot.set_value("bad_sot_key")
        user.find(kind=ui.button, content="Fetch & Inspect Key").click()
        await user.should_see("Invalid / Errored")
        await user.should_see("Invalid TLS Private Key — Profile Errored (Cannot Save)")
        save_btn_sot = next(
            b for b in main_editor.descendants() if isinstance(b, ui.button) and b.text == "Save Profile to Redis"
        )
        assert save_btn_sot.enabled is False
        assert fake_store.find_profile_by_name("certificates", "bad_sot_key") is None

        # Now return a valid private key PEM from Source of Truth URL -> error clears & save succeeds!
        monkeypatch.setattr(profiles_view, "fetch_sot_text", lambda **kwargs: key_pem)
        user.find(kind=ui.button, content="Fetch & Inspect Key").click()
        await user.should_see("TLS Private Key Information")
        assert save_btn_sot.enabled is True
        user.find(kind=ui.button, content="Save Profile to Redis").click()
        assert fake_store.find_profile_by_name("certificates", "bad_sot_key") is not None
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_github_source_of_truth_ui_pull_updated_badges_resync_and_multi_repo_push(
    fake_store: RedisStore,
) -> None:
    """Verify end-to-end GitHub Source-of-Truth UI:
    - Left-hand 'Source of Truth' -> 'GitHub' menu section for creating multiple GitHub profiles (Org, Repo, PAT)
    - Pulling Output Profiles, Profiles, Deployments, and Full Composers from GitHub into local Redis
    - Editing pulled entries in Redis flags them with coloured updated icons and left-menu updated-count badges
    - Resyncing an individual modified entry from GitHub restores the Git version and clears the updated badge
    - Committing & pushing changes back to GitHub (and promoting to a second GitHub repo) with auto-generated commit messages."""
    import fakeredis
    import httpx

    from app.config import get_settings
    from app.github_sync import set_github_http_transport_for_tests
    from tests.test_github_sync import InMemoryGitHubServer, _seed_sample_repo_files

    gh_server = InMemoryGitHubServer()
    seed_store = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    gh_server.create_repo(
        org="corp-gitops",
        repo="edge-staging",
        pat="ghp_ui_staging_pat_1111",
        initial_files=_seed_sample_repo_files(seed_store),
    )
    gh_server.create_repo(
        org="corp-gitops",
        repo="edge-production",
        pat="ghp_ui_prod_pat_2222",
        initial_files=None,
    )
    set_github_http_transport_for_tests(httpx.MockTransport(gh_server.handler))

    def _updated_nav_badge(drawer: Any, nav_label: str) -> ui.badge:
        btn = next(
            b for b in drawer.descendants() if isinstance(b, ui.button) and "nd-nav-btn" in b._classes and b.text == nav_label
        )
        return next(
            b for b in btn.descendants() if isinstance(b, ui.badge) and "nd-nav-updated-badge" in b._classes
        )

    try:
        async with user_simulation() as user:
            mount_spa_page(fake_store)
            await user.open("/")
            left_drawer = next(iter(user.find(ui.left_drawer).elements))
            saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
            main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

            await user.should_see("Source of Truth")
            gh_nav_btn = next(
                b for b in left_drawer.descendants() if isinstance(b, ui.button) and "nd-nav-btn" in b._classes and b.text == "GitHub"
            )
            assert gh_nav_btn._props.get("icon") is None
            assert any("nd-nav-github-svg" in getattr(el, "_classes", []) for el in gh_nav_btn.descendants())
            user.find(kind=ui.button, content="GitHub").click()

            # 1. Create Staging GitHub profile via UI (verifying Repo & PAT modal BEFORE saving!)
            _click_sidebar_add(user, saved_panel)
            await user.should_see("Create GitHub Profile")
            await user.should_see("Verify Repo & PAT")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "GitHub Profile Name *"
            ).set_value("Staging Repo")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "GitHub Organization / Owner *"
            ).set_value("corp-gitops")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Repository Name *"
            ).set_value("edge-staging")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Personal Access Token (PAT) *"
            ).set_value("ghp_ui_staging_pat_1111")

            # Click 'Verify Repo & PAT' while creating -> opens 4-stage Verify modal with logs & Close button
            user.find(kind=ui.button, content="Verify Repo & PAT").click()
            await user.should_see("GitHub Connection Verified")
            await user.should_see("Connecting")
            await user.should_see("Authentication")
            await user.should_see("Checking Branch")
            await user.should_see("Checking Subdirectory & Layout")
            verify_logs_ta = next(
                ta for ta in user.find(ui.textarea).elements if "nd-github-verify-logs" in ta._classes
            )
            assert "[CONNECT]" in str(verify_logs_ta.value)
            assert "[AUTH]" in str(verify_logs_ta.value)
            assert "[CHECK]" in str(verify_logs_ta.value)
            verify_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-verify-modal-close-btn" in b._classes
            )
            assert verify_close_btn.visible is True
            UserInteraction(user, {verify_close_btn}, ui.button).click()

            user.find(kind=ui.button, content="Save GitHub Profile").click()
            await user.should_see("Synchronize Repository & Local Redis")
            assert any("nd-entry-github-svg" in getattr(el, "_classes", []) for el in saved_panel.descendants())

            # 2. Pull from Staging Repo into local Redis -> verify Pull Confirmation modal (Cancel then Confirm) + 4-stage Pull modal
            user.find(kind=ui.button, content="Pull from GitHub").click()
            await user.should_see("Confirm Pull from GitHub")
            await user.should_see("corp-gitops/edge-staging")
            cancel_pull_btn = next(
                b for b in user.find(ui.button).elements if "nd-cancel-github-pull-btn" in b._classes
            )
            UserInteraction(user, {cancel_pull_btn}, ui.button).click()
            assert len(fake_store.list_outputs()) == 0

            user.find(kind=ui.button, content="Pull from GitHub").click()
            await user.should_see("Confirm Pull from GitHub")
            confirm_pull_btn = next(
                b for b in user.find(ui.button).elements if "nd-confirm-github-pull-btn" in b._classes
            )
            UserInteraction(user, {confirm_pull_btn}, ui.button).click()
            await user.should_see("Pull from GitHub Completed")
            await user.should_see("Connecting")
            await user.should_see("Authentication")
            await user.should_see("Fetching")
            await user.should_see("Importing to Redis")
            pull_logs_ta = next(
                ta for ta in user.find(ui.textarea).elements if "nd-github-pull-logs" in ta._classes
            )
            assert "[FETCH]" in str(pull_logs_ta.value)
            assert "[IMPORT]" in str(pull_logs_ta.value)
            pull_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-pull-modal-close-btn" in b._classes
            )
            assert pull_close_btn.visible is True
            UserInteraction(user, {pull_close_btn}, ui.button).click()
            assert len(fake_store.list_outputs()) == 1
            assert len(fake_store.list_profiles("rate_limit")) == 1
            assert len(fake_store.list_deployments("api_gateway")) == 1
            assert len(fake_store.list_compositions()) == 1
            assert _updated_nav_badge(left_drawer, "Output Profiles").visible is False
            assert _updated_nav_badge(left_drawer, "Rate Limiting").visible is False

            # 3. Edit Output Profile and Rate Limit Profile in Redis -> verify coloured updated icon & left-menu badge!
            user.find(kind=ui.button, content="Output Profiles").click()
            await user.should_see("NIM Git Output")
            out_edit_btn = next(
                b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
            )
            UserInteraction(user, {out_edit_btn}, ui.button).click()
            out_desc_inp = next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Description"
            )
            out_desc_inp.set_value("Accidental local edit")
            user.find(kind=ui.button, content="Update in Redis").click()

            out_upd_bdg = _updated_nav_badge(left_drawer, "Output Profiles")
            assert out_upd_bdg.visible is True and out_upd_bdg.text == "1"
            assert any("nd-entry-git-updated-icon" in getattr(el, "_classes", []) for el in saved_panel.descendants())
            # Top-screen GitHub logo reminder button appears when local changes are ready to be committed!
            await user.should_see("Local changes ready to commit (1)")
            assert any(
                isinstance(b, ui.button) and "nd-github-commit-reminder-btn" in b._classes
                for b in user.find(ui.button).elements
            )

            # Resync Output Profile from GitHub via the Resync icon in Available Entries -> reverts & clears badge + top reminder!
            resync_btn = next(
                b for b in saved_panel.descendants() if isinstance(b, ui.button) and "nd-entry-resync-btn" in b._classes
            )
            UserInteraction(user, {resync_btn}, ui.button).click()
            await user.should_see("Confirm Resync")
            user.find(kind=ui.button, content="Confirm Resync").click()
            assert fake_store.get_output("out-git-1")["description"] == "From GitHub"
            assert out_upd_bdg.visible is False
            assert not any("nd-entry-git-updated-icon" in getattr(el, "_classes", []) for el in saved_panel.descendants())
            assert not any(
                isinstance(b, ui.button) and "nd-github-commit-reminder-btn" in b._classes
                for b in user.find(ui.button).elements
            )

            # 4. Edit Rate Limit profile -> updated badge & top-bar GitHub reminder appear; click top-bar GitHub reminder!
            user.find(kind=ui.button, content="Rate Limiting").click()
            rl_edit_btn = next(
                b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "edit"
            )
            UserInteraction(user, {rl_edit_btn}, ui.button).click()
            rate_inp = next(
                inp for inp in main_editor.descendants()
                if isinstance(inp, ui.input) and inp._props.get("label") == "Permitted Rate (e.g. 100r/s or 60r/m)"
            )
            rate_inp.set_value("350r/s")
            user.find(kind=ui.button, content="Update Profile in Redis").click()

            rl_upd_bdg = _updated_nav_badge(left_drawer, "Rate Limiting")
            assert rl_upd_bdg.visible is True and rl_upd_bdg.text == "1"
            assert any("nd-entry-git-updated-icon" in getattr(el, "_classes", []) for el in saved_panel.descendants())
            await user.should_see("Local changes ready to commit (1)")

            # Also create a brand-new DNS Resolver profile while GitHub is configured -> flagged as needing push to Git!
            user.find(kind=ui.button, content="DNS Resolvers").click()
            _click_sidebar_add(user, saved_panel)
            next(
                inp for inp in main_editor.descendants()
                if isinstance(inp, ui.input) and "Resolver Profile Name" in str(inp._props.get("label") or "")
            ).set_value("git_new_resolver")
            user.find(kind=ui.button, content="Save Profile to Redis").click()
            await user.should_see("Needs Push to GitHub")
            assert _updated_nav_badge(left_drawer, "DNS Resolvers").visible is True
            assert any("nd-entry-git-pending-icon" in getattr(el, "_classes", []) for el in saved_panel.descendants())
            await user.should_see("Local changes ready to commit (2)")

            # Click the top-screen GitHub logo reminder button -> opens GitHub profile ready to Commit & Push!
            top_rem_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-commit-reminder-btn" in b._classes
            )
            UserInteraction(user, {top_rem_btn}, ui.button).click()
            await user.should_see("Pending Commit & Push (2)")
            commit_preview = next(
                ta for ta in main_editor.descendants() if isinstance(ta, ui.textarea) and "nd-github-commit-preview" in ta._classes
            )
            assert "rate_limit/rl_git_100" in str(commit_preview.value)
            assert "resolvers/git_new_resolver" in str(commit_preview.value)

            # Click Commit & Push to GitHub -> verify Push Confirmation modal (repo + object counts) -> Cancel then Confirm -> 4-stage progress modal
            user.find(kind=ui.button, content="Commit & Push to GitHub").click()
            await user.should_see("Confirm Commit & Push to GitHub")
            await user.should_see("corp-gitops/edge-staging")
            await user.should_see("2 total")
            cancel_push_btn = next(
                b for b in user.find(ui.button).elements if "nd-cancel-github-push-btn" in b._classes
            )
            UserInteraction(user, {cancel_push_btn}, ui.button).click()
            assert rl_upd_bdg.visible is True

            user.find(kind=ui.button, content="Commit & Push to GitHub").click()
            await user.should_see("Confirm Commit & Push to GitHub")
            confirm_push_btn = next(
                b for b in user.find(ui.button).elements if "nd-confirm-github-push-btn" in b._classes
            )
            UserInteraction(user, {confirm_push_btn}, ui.button).click()
            await user.should_see("Committed & Pushed to GitHub")
            await user.should_see("Connecting")
            await user.should_see("Authentication")
            await user.should_see("Committing")
            await user.should_see("Pushing")
            close_modal_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-push-modal-close-btn" in b._classes
            )
            assert close_modal_btn.visible is True
            UserInteraction(user, {close_modal_btn}, ui.button).click()

            assert rl_upd_bdg.visible is False
            assert _updated_nav_badge(left_drawer, "DNS Resolvers").visible is False
            assert not any(
                isinstance(b, ui.button) and "nd-github-commit-reminder-btn" in b._classes
                for b in user.find(ui.button).elements
            )
            stg_branch_files = gh_server.get_branch_files("corp-gitops", "edge-staging")
            assert stg_branch_files["profiles/rate_limit/rl_git_100.json"]["data"]["rate"] == "350r/s"
            assert "profiles/resolvers/git_new_resolver.json" in stg_branch_files

            # 5. Create second GitHub profile ('Production Repo') with an invalid PAT first to verify modal error logs & evidence,
            #    then fix PAT and verify first push creates non-existent subdirectory ('envs/prod') and commits all 5 entries!
            _click_sidebar_add(user, saved_panel)
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "GitHub Profile Name *"
            ).set_value("Production Repo")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "GitHub Organization / Owner *"
            ).set_value("corp-gitops")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Repository Name *"
            ).set_value("edge-production")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Personal Access Token (PAT) *"
            ).set_value("ghp_wrong_pat_for_modal_test")
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Repository Subdirectory (optional)"
            ).set_value("envs/prod")
            user.find(kind=ui.button, content="Save GitHub Profile").click()

            # Trigger failing 'Verify Repo & PAT' while editing -> modal displays Error & Diagnostic Evidence + HTTP 401 Bad credentials + Close button!
            user.find(kind=ui.button, content="Verify Repo & PAT").click()
            await user.should_see("GitHub Connection Failed")
            await user.should_see("Error & Diagnostic Evidence")
            await user.should_see("Bad credentials")
            verify_err_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-verify-modal-close-btn" in b._classes
            )
            UserInteraction(user, {verify_err_close_btn}, ui.button).click()

            # Trigger failing pull -> Confirm Pull -> Pull modal displays Error & Diagnostic Evidence + HTTP 401 Bad credentials + Close button!
            user.find(kind=ui.button, content="Pull from GitHub").click()
            await user.should_see("Confirm Pull from GitHub")
            await user.should_see("corp-gitops/edge-production")
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-confirm-github-pull-btn" in b._classes)},
                ui.button,
            ).click()
            await user.should_see("Pull Failed")
            await user.should_see("Error & Diagnostic Evidence")
            await user.should_see("Bad credentials")
            pull_err_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-pull-modal-close-btn" in b._classes
            )
            UserInteraction(user, {pull_err_close_btn}, ui.button).click()

            # Trigger failing push -> Confirm Commit & Push -> modal displays Error & Diagnostic Evidence + HTTP 401 Bad credentials + Close button!
            user.find(kind=ui.button, content="Commit & Push to GitHub").click()
            await user.should_see("Confirm Commit & Push to GitHub")
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-confirm-github-push-btn" in b._classes)},
                ui.button,
            ).click()
            await user.should_see("Commit & Push Failed")
            await user.should_see("Error & Diagnostic Evidence")
            await user.should_see("Bad credentials")
            err_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-push-modal-close-btn" in b._classes
            )
            UserInteraction(user, {err_close_btn}, ui.button).click()

            # Enter valid PAT, select all local entries, verify confirmation counts (1 output, 2 profiles, 1 deployment, 1 composer = 5 total), and push cleanly to 'envs/prod'
            next(
                inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "Personal Access Token (PAT) *"
            ).set_value("ghp_ui_prod_pat_2222")
            user.find(kind=ui.button, content="Select All Local Entries").click()
            commit_preview_prod = next(
                ta for ta in main_editor.descendants() if isinstance(ta, ui.textarea) and "nd-github-commit-preview" in ta._classes
            )
            assert "- Output Profiles: NIM Git Output" in str(commit_preview_prod.value)
            assert "rate_limit/rl_git_100" in str(commit_preview_prod.value)
            assert "resolvers/git_new_resolver" in str(commit_preview_prod.value)
            assert "- Deployments: api_gateway/Petstore Git GW" in str(commit_preview_prod.value)
            assert "- Full Composers: Prod Git Full" in str(commit_preview_prod.value)
            user.find(kind=ui.button, content="Commit & Push to GitHub").click()
            await user.should_see("Confirm Commit & Push to GitHub")
            await user.should_see("corp-gitops/edge-production")
            await user.should_see("5 total")
            counts_card = next(
                el for el in user.find(ui.column).elements if "nd-push-confirm-counts" in el._classes
            )
            counts_texts = [el.text for el in counts_card.descendants() if hasattr(el, "text")]
            assert "Output Profiles" in counts_texts
            assert "Profiles" in counts_texts
            assert "Deployments" in counts_texts
            assert "Full Composers" in counts_texts
            UserInteraction(
                user,
                {next(b for b in user.find(ui.button).elements if "nd-confirm-github-push-btn" in b._classes)},
                ui.button,
            ).click()
            await user.should_see("Committed & Pushed to GitHub")
            ok_close_btn = next(
                b for b in user.find(ui.button).elements if "nd-github-push-modal-close-btn" in b._classes
            )
            UserInteraction(user, {ok_close_btn}, ui.button).click()
            prod_files = gh_server.get_branch_files("corp-gitops", "edge-production")
            assert "envs/prod/.gitkeep" in prod_files
            assert len([p for p in prod_files if p.startswith("envs/prod/") and p.endswith(".json")]) == 5
            await asyncio.sleep(0.05)
    finally:
        set_github_http_transport_for_tests(None)


@pytest.mark.asyncio
async def test_spa_nginx_licenses_jwt_expiry_and_composer_injection(fake_store: RedisStore) -> None:
    """Verify NGINX Licenses left-menu view, live JWT expiration parsing (f5_sat), Redis-only storage,
    and Full Composer .output.license injection via license_name reference."""
    import json

    from app.builder import build_api_gateway_declaration
    from app.ui.apigw_view import default_apigw_state

    out_rec = fake_store.save_output(
        name="NIM License Target",
        output_data={
            "type": "nms",
            "synchronous": True,
            "nms": {
                "url": "https://nim.example.com",
                "username": "admin",
                "password": "secret",
                "instancegroup": "prod-ig",
                "synctime": 0,
            },
        },
    )
    agw_decl = build_api_gateway_declaration(default_apigw_state(), fake_store)
    dep_rec = fake_store.save_deployment(
        name="Petstore Licensed GW",
        use_case="api_gateway",
        declaration=agw_decl,
        ui_state=default_apigw_state(),
    )

    sample_jwt = build_sample_nginx_license_jwt(
        sub="FNI-97xxxde-b93a-4465-b07b-514a0xxxx058",
        iat=1726784928,
        iss="F5 Inc.",
        aud="urn: f5:teem",
        jti="8axxxx270-76d6-11ef-9d89-e959a8xxxx65",
        f5_order_type="paid",
        f5_sat=1783900800,
    )

    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        saved_panel = next(el for el in user.find(ui.column).elements if "nd-saved-panel" in el._classes)
        main_editor = next(el for el in user.find(ui.column).elements if "nd-main-editor" in el._classes)

        # Navigate to NGINX Licenses in the left-hand menu
        user.find(kind=ui.button, content="NGINX Licenses").click()
        await user.should_see("NGINX Licenses (Redis only)")
        _assert_right_editor_empty(main_editor)

        # Click Add and paste the JWT token -> verify no 'Load Sample JWT' button and decoded expiration date (@1783900800 -> Mon, 13 Jul 2026 00:00:00 UTC)
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Create NGINX License")
        await user.should_see("Redis Only · Never Pushed to GitHub")
        await user.should_not_see("Load Sample JWT")

        lic_name_inp = next(
            inp for inp in main_editor.descendants() if isinstance(inp, ui.input) and inp._props.get("label") == "License Name *"
        )
        lic_name_inp.set_value("Prod NGINX Plus JWT")

        jwt_ta = next(
            ta for ta in main_editor.descendants() if isinstance(ta, ui.textarea) and ta._props.get("label") == "JWT License Token"
        )
        jwt_ta.set_value(sample_jwt)
        await user.should_see("NGINX JWT License Information")
        await user.should_see("Mon, 13 Jul 2026 00:00:00 UTC  (@1783900800)")
        await user.should_see("FNI-97xxxde-b93a-4465-b07b-514a0xxxx058")

        proxy_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Forward Proxy (IP:port or FQDN:port)"
        )
        proxy_inp.set_value("proxy.corp.local:3128")

        user.find(kind=ui.button, content="Save License to Redis").click()
        await user.should_see("Update License in Redis")
        await user.should_not_see("Load Sample JWT")
        assert len(fake_store.list_licenses()) == 1
        assert "git_sync" not in fake_store.list_licenses()[0]

        # Navigate to Saved & Full Composer and select 'Prod NGINX Plus JWT'
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        _click_sidebar_add(user, saved_panel)
        await user.should_see("Full Declaration Composer")

        comp_name_inp = next(
            inp
            for inp in main_editor.descendants()
            if isinstance(inp, ui.input) and inp._props.get("label") == "Profile / Composer Name *"
        )
        comp_name_inp.set_value("Licensed Petstore Full Config")

        saved_lic = fake_store.list_licenses()[0]
        lic_select = next(
            sel
            for sel in main_editor.descendants()
            if isinstance(sel, ui.select) and sel._props.get("label") == "Select NGINX License (Unique ID — Redis Only)"
        )
        assert lic_select.options[saved_lic["id"]].startswith("Prod NGINX Plus JWT")
        lic_select.set_value(saved_lic["id"])

        # Verify live preview injects .output.license
        cm_editor = next(ed for ed in main_editor.descendants() if isinstance(ed, ui.codemirror))
        preview_obj = json.loads(cm_editor.value)
        assert preview_obj["output"]["license"]["token"] == sample_jwt
        assert preview_obj["output"]["license"]["proxy"] == "proxy.corp.local:3128"
        assert preview_obj["output"]["nms"]["instancegroup"] == out_rec["output"]["nms"]["instancegroup"]
        assert preview_obj["declaration"]["http"]["servers"][0]["name"] == dep_rec["declaration"]["http"]["servers"][0]["name"]

        # Save Full Composer -> Redis record references license by UUID ONLY (no raw JWT token)
        user.find(kind=ui.button, content="Save Composer to Redis").click()
        await user.should_see("Update Composer")
        saved_comps = fake_store.list_compositions()
        assert len(saved_comps) == 1
        assert saved_comps[0]["license_id"] == saved_lic["id"]
        assert "license_name" not in saved_comps[0]
        assert sample_jwt not in json.dumps(saved_comps[0])

        # Return to NGINX Licenses -> click Delete -> verify clean Confirm Deletion modal (no valid/invalid impact warning)
        user.find(kind=ui.button, content="NGINX Licenses").click()
        del_btn = next(
            b for b in saved_panel.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        )
        UserInteraction(user, {del_btn}, ui.button).click()
        await user.should_see("Confirm Deletion")
        await user.should_not_see("will become invalid")
