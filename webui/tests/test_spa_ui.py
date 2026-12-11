"""Automated NiceGUI SPA UI interaction tests across all navigation views and Dark/Light theme."""

from __future__ import annotations

import asyncio

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from app.store import RedisStore
from app.ui.shell import mount_spa_page


@pytest.mark.asyncio
async def test_spa_navigation_and_persistence_flows(fake_store: RedisStore) -> None:
    async with user_simulation() as user:
        mount_spa_page(fake_store)
        await user.open("/")
        await user.should_see("NGINX Declarative Studio")
        await user.should_see("Output Profiles (.output)")

        # Save default Output Profile via UI button
        user.find(kind=ui.button, content="Save Output Profile to Redis").click()
        await user.should_see("Update in Redis")
        assert len(fake_store.list_outputs()) == 1

        # Toggle Dark / Light theme
        user.find(kind=ui.button, content="Light").click()
        await user.should_see("Dark")
        user.find(kind=ui.button, content="Dark").click()
        await user.should_see("Light")

        # Navigate through all Reusable Profile sections and save each default profile
        for nav_label, expected_heading, cat_key in [
            ("Authentication", "Authentication Profiles", "authentication"),
            ("Authorization", "Authorization Profiles", "authorization"),
            ("Rate Limiting", "Rate Limiting Profiles", "rate_limit"),
            ("DNS Resolvers", "DNS Resolver Profiles", "resolvers"),
            ("WAF Policies", "F5 WAF Policies & Log Profiles", "waf"),
            ("TLS & Cache Zones", "TLS Certificates & Cache Zones", "certificates"),
        ]:
            user.find(kind=ui.button, content=nav_label).click()
            await user.should_see(expected_heading)
            user.find(kind=ui.button, content="Save Profile to Redis").click()
            await user.should_see("Update Profile in Redis")
            assert len(fake_store.list_profiles(cat_key)) == 1

        # Navigate to API Gateway Builder, inspect OpenAPI, and save deployment
        user.find(kind=ui.button, content="API Gateway").click()
        await user.should_see("API Gateway Builder")
        await user.should_see("Petstore Inventory API")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        assert len(fake_store.list_deployments("api_gateway")) == 1

        # Navigate to Reverse Proxy / LB Builder and save deployment
        user.find(kind=ui.button, content="Reverse Proxy / LB").click()
        await user.should_see("Reverse Proxy & Load Balancer Builder")
        user.find(kind=ui.button, content="Save Deployment to Redis").click()
        await user.should_see("Update Deployment")
        assert len(fake_store.list_deployments("reverse_proxy")) == 1

        # Navigate to Saved Deployments & Full Composer
        user.find(kind=ui.button, content="Saved & Full Composer").click()
        await user.should_see("Saved Deployments & Full Declaration Composer")
        await user.should_see("Full Declarative JSON Composer")
        await user.should_see("Petstore API Gateway")
        await user.should_see("Web App Reverse Proxy & Load Balancer")
        await asyncio.sleep(0.05)
