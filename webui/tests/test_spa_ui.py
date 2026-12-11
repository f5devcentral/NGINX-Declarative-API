"""Automated NiceGUI SPA UI interaction tests across all navigation views, badges, WAF/TLS SoT, and Developer Portal."""

from __future__ import annotations

import asyncio

import pytest
from nicegui import ui
from nicegui.testing import UserInteraction, user_simulation

from app.store import RedisStore
from app.ui.shell import mount_spa_page


@pytest.mark.asyncio
async def test_spa_navigation_badges_sot_and_devportal_expansion(fake_store: RedisStore) -> None:
    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        await user.should_see("NGINX Declarative Studio")
        await user.should_see("Output Profiles (.output)")
        await user.should_see("Profiles")

        # Verify contextual tooltips are rendered above the field/pointer and GitOps Sync Interval defaults to 0
        tooltips = list(user.find(ui.tooltip).elements)
        assert len(tooltips) >= 8
        assert all(t._props.get("anchor") == "top middle" and t._props.get("self") == "bottom middle" for t in tooltips)

        # Save default Output Profile via UI button
        user.find(kind=ui.button, content="Save Output Profile to Redis").click()
        await user.should_see("Update in Redis")
        outputs = fake_store.list_outputs()
        assert len(outputs) == 1
        assert outputs[0]["output"]["nms"]["synctime"] == 0

        # Toggle Dark / Light theme
        user.find(kind=ui.button, content="Light").click()
        await user.should_see("Dark")
        user.find(kind=ui.button, content="Dark").click()
        await user.should_see("Light")

        # Navigate through all Reusable Profile sections (including TLS and Cache Profiles) and save each default profile
        for nav_label, expected_heading, cat_key in [
            ("Authentication", "Authentication Profiles", "authentication"),
            ("Authorization", "Authorization Profiles", "authorization"),
            ("Rate Limiting", "Rate Limiting Profiles", "rate_limit"),
            ("DNS Resolvers", "DNS Resolver Profiles", "resolvers"),
            ("WAF Policies", "F5 WAF Policies & Log Profiles", "waf"),
            ("TLS", "TLS", "certificates"),
            ("Cache Profiles", "Cache Profiles", "cache"),
        ]:
            user.find(kind=ui.button, content=nav_label).click()
            await user.should_see(expected_heading)
            user.find(kind=ui.button, content="Save Profile to Redis").click()
            await user.should_see("Update Profile in Redis")
            assert len(fake_store.list_profiles(cat_key)) == 1

        # Navigate to API Gateway Builder, verify Saved in Redis section and Developer Portal expansion behavior
        user.find(kind=ui.button, content="API Gateway").click()
        await user.should_see("API Gateway Builder")
        await user.should_see("Saved in Redis (0)")
        await user.should_see("Petstore Inventory API")

        devportal_exp = next(
            el for el in user.find(ui.expansion).elements if el._props.get("label") == "Developer Portal"
        )
        assert devportal_exp.value is False  # starts closed by default

        devportal_exp.open()
        assert devportal_exp.value is True

        user.find(kind=ui.switch, content="Publish Developer Portal").click()
        await user.should_see("Portal Type")
        assert devportal_exp.value is True  # stays open after enabling!

        # Select another portal type and confirm expansion remains open
        portal_select = next(
            el for el in user.find(ui.select).elements if el._props.get("label") == "Portal Type"
        )
        portal_select.set_value("backstage")
        await user.should_see("Component Name *")
        assert devportal_exp.value is True  # stays open after changing portal type!

        # Reset portal to disabled so sample deployment saves without extra required fields if needed, or keep valid backstage
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Saved in Redis (1)")
        assert len(fake_store.list_deployments("api_gateway")) == 1

        # Navigate to Reverse Proxy / LB Builder, verify Saved in Redis section, and save deployment
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("Reverse Proxy & Load Balancer Builder")
        await user.should_see("Saved in Redis (0)")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Saved in Redis (1)")
        assert len(fake_store.list_deployments("reverse_proxy")) == 1

        # Navigate to Stream (TCP / UDP) Builder, save deployment, and test delete confirmation popup
        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
        await user.should_see("Stream Servers Builder (TCP / UDP)")
        await user.should_see("Saved in Redis (0)")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        await user.should_see("Saved in Redis (1)")
        assert len(fake_store.list_deployments("stream")) == 1

        # Click the delete button inside "Saved in Redis (1)" and verify confirmation popup blocks accidental deletion
        saved_card = next(
            el for el in user.find(ui.card).elements if any("Saved in Redis" in str(getattr(c, "text", "")) for c in el.descendants())
        )
        del_btn = next(
            b for b in saved_card.descendants() if isinstance(b, ui.button) and b._props.get("icon") == "delete_outline"
        )
        UserInteraction(user, {del_btn}, ui.button).click()
        await user.should_see("Confirm Deletion")
        # Cancel keeps the deployment intact in Redis
        user.find(kind=ui.button, content="Cancel").click()
        assert len(fake_store.list_deployments("stream")) == 1

        # Open confirmation dialog again and confirm deletion, then re-save for the Composer test
        UserInteraction(user, {del_btn}, ui.button).click()
        await user.should_see("Confirm Deletion")
        user.find(kind=ui.button, content="Delete").click()
        await user.should_see("Saved in Redis (0)")
        assert len(fake_store.list_deployments("stream")) == 0
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Saved in Redis (1)")
        assert len(fake_store.list_deployments("stream")) == 1

        # Navigate to Saved Deployments & Full Composer (Persisted Deployments in Redis at top)
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        await user.should_see("Saved Deployments & Full Declaration Composer")
        await user.should_see("Persisted Deployments in Redis (3)")
        await user.should_see("Full Declarative JSON Composer")
        await user.should_see("Petstore API Gateway")
        await user.should_see("Web App Reverse Proxy & Load Balancer")
        await user.should_see("TCP & UDP Stream Load Balancer")
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_stream_builder_upstream_rename_and_delete_keeps_listeners_synced(fake_store: RedisStore) -> None:
    """Reproduce deleting an upstream pool + renaming the remaining pool ('Sample DNS LB') without breaking listener selects."""
    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        user.find(kind=ui.button, content="Stream (TCP / UDP)").click()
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

        # Verify both stream listeners AND both 'Target Stream Upstream *' selects still rendered without crashing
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

        # Remaining listener's Target Stream Upstream select stays visible and automatically tracks 'dns_pool'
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
        await user.should_see("Saved in Redis (1)")

        saved = fake_store.list_deployments("stream")
        assert len(saved) == 1
        assert saved[0]["name"] == "Sample DNS LB"
        assert saved[0]["declaration"]["layer4"]["upstreams"][0]["name"] == "dns_pool"
        assert saved[0]["declaration"]["layer4"]["servers"][0]["upstream"] == "dns_pool"
        await asyncio.sleep(0.05)
