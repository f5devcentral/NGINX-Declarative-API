"""Tests for v5.7 builder & cross-validation against upstream src/V5_7_NginxConfigDeclaration.py."""

from __future__ import annotations

import sys
from pathlib import Path

from app.builder import (
    build_and_validate_output,
    build_api_gateway_declaration,
    build_reverse_proxy_declaration,
    compose_full_declaration,
    validate_reusable_profile,
)
from app.store import RedisStore
from app.ui.apigw_view import default_apigw_state
from app.ui.rplb_view import default_rplb_state
from app.ui.profiles_view import SAMPLE_WAF_POLICY_JSON

# Import upstream v5.7 Pydantic ConfigDeclaration from repo src/ to prove 100% fidelity
REPO_SRC = Path(__file__).resolve().parents[2] / "src"
if str(REPO_SRC) not in sys.path:
    sys.path.insert(0, str(REPO_SRC))

import V5_7_NginxConfigDeclaration as upstream_v57  # noqa: E402


def _seed_all_reusable_profiles(store: RedisStore) -> None:
    for cat, sub, payload in [
        (
            "authentication",
            "client",
            {
                "name": "corp_jwt",
                "type": "jwt",
                "jwt": {
                    "realm": "Edge API",
                    "key": "https://idp.example.com/.well-known/jwks.json",
                    "jwt_type": "signed",
                    "cachetime": 120,
                },
            },
        ),
        (
            "authentication",
            "server",
            {
                "name": "gitops_bearer",
                "type": "token",
                "token": {"type": "bearer", "token": "secret-gitops-token"},
            },
        ),
        (
            "authorization",
            "jwt",
            {
                "name": "ops_rbac",
                "type": "jwt",
                "jwt": {"claims": [{"name": "roles", "value": ["admin", "ops"], "errorcode": 403}]},
            },
        ),
        (
            "rate_limit",
            "http_rate_limit",
            {"name": "rl_edge", "key": "$binary_remote_addr", "size": "10m", "rate": "50r/s"},
        ),
        (
            "resolvers",
            "dns_resolver",
            {"name": "corp_dns", "address": "1.1.1.1", "valid": "10s", "ipv4": True, "ipv6": False, "timeout": "15s"},
        ),
        (
            "waf",
            "policy",
            {
                "type": "app_protect",
                "name": "strict_api_waf",
                "active_tag": "v1",
                "versions": [
                    {
                        "tag": "v1",
                        "displayName": "v1",
                        "description": "Blocking",
                        "contents": SAMPLE_WAF_POLICY_JSON,
                    }
                ],
            },
        ),
        (
            "waf",
            "log_profile",
            {
                "type": "app_protect",
                "app_protect": {"name": "waf_sec_log", "format": "default", "type": "blocked"},
            },
        ),
        (
            "certificates",
            "certificate",
            {"type": "certificate", "name": "edge_cert", "contents": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"},
        ),
        (
            "certificates",
            "key",
            {"type": "key", "name": "edge_key", "contents": "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----"},
        ),
    ]:
        p_name, r_sub, clean = validate_reusable_profile(cat, sub, payload)
        store.save_profile(category=cat, name=p_name, data=clean, subtype=r_sub)


def test_api_gateway_full_declaration_matches_upstream_v57(fake_store: RedisStore) -> None:
    _seed_all_reusable_profiles(fake_store)

    output_dict = build_and_validate_output(
        {
            "type": "nms",
            "synchronous": True,
            "nms": {
                "url": "https://nim.example.com",
                "username": "admin",
                "password": "secret",
                "instancegroup": "prod-apigw",
                "synctime": 60,
                "modules": ["ngx_http_app_protect_module", "ngx_http_js_module"],
            },
            "license": {
                "_enabled": True,
                "endpoint": "product.connect.nginx.com",
                "token": "eyJhbGciOiJFUzI1NiJ9.test",
                "ssl_verify": True,
                "grace_period": False,
            },
        }
    )

    agw_state = default_apigw_state()
    agw_state["resolver_profile"] = "corp_dns"
    agw_state["openapi_server_auth_profile"] = "gitops_bearer"
    agw_state["listen"].update({"tls_enabled": True, "certificate": "edge_cert", "key": "edge_key", "address": "443", "http2": True})
    agw_state["authentication"] = {"client_profiles": ["corp_jwt"], "enforce_on_paths": True, "paths": ["/pets"]}
    agw_state["authorization_rules"] = [{"profile": "ops_rbac", "enforce_on_paths": True, "paths": ["/pets/{petId}"]}]
    agw_state["rate_limit_rules"] = [{"profile": "rl_edge", "httpcode": 429, "burst": 10, "delay": 0, "enforce_on_paths": False, "paths": []}]
    agw_state["location_waf"] = {
        "enabled": True,
        "policy": "strict_api_waf",
        "log_enabled": True,
        "log_profile_name": "waf_sec_log",
        "log_destination": "syslog:server=127.0.0.1:514",
    }
    agw_state["developer_portal"].update({"enabled": True, "type": "readme", "readme_api_key": "rdme_key", "readme_unique_id": "petstore-v1"})
    agw_state["visibility"].update({"enabled": True, "moesif_application_id": "moesif-app-123"})

    decl_dict = build_api_gateway_declaration(agw_state, fake_store)
    full_dict = compose_full_declaration(output_dict, decl_dict)

    # Validate directly against upstream src/V5_7_NginxConfigDeclaration.py!
    parsed = upstream_v57.ConfigDeclaration.model_validate(full_dict)
    assert parsed.output.type == "nms"
    assert len(parsed.declaration.resolvers) == 1
    assert len(parsed.declaration.authentication.client) == 1
    assert len(parsed.declaration.authentication.server) == 1
    assert len(parsed.declaration.authorization) == 1
    assert len(parsed.declaration.http.policies) == 1
    assert len(parsed.declaration.http.log_profiles) == 1
    assert len(parsed.declaration.http.rate_limit) == 1
    assert parsed.declaration.http.servers[0].locations[0].apigateway.api_gateway.enforce_bodies is True


def test_reverse_proxy_l7_and_l4_matches_upstream_v57(fake_store: RedisStore) -> None:
    _seed_all_reusable_profiles(fake_store)

    output_dict = build_and_validate_output(
        {
            "type": "nginxone",
            "synchronous": False,
            "nginxone": {
                "url": "https://console.nginxlab.net",
                "namespace": "production",
                "token": "n1-token",
                "configsyncgroup": "global-edge",
                "synctime": 30,
                "modules": ["ngx_stream_js_module"],
            },
        }
    )

    rp_state = default_rplb_state()
    rp_state["http_upstreams"][0]["resolver"] = "corp_dns"
    rp_state["http_servers"][0]["resolver"] = "corp_dns"
    rp_state["http_servers"][0]["waf"] = {"enabled": True, "policy": "strict_api_waf"}
    loc = rp_state["http_servers"][0]["locations"][0]
    loc["client_auth_profiles"] = ["corp_jwt"]
    loc["server_auth_profile"] = "gitops_bearer"
    loc["authorization_profile"] = "ops_rbac"
    loc["rate_limit_profile"] = "rl_edge"

    rp_state["layer4_upstreams"] = [
        {
            "name": "pg_cluster",
            "resolver": "corp_dns",
            "origins": [{"server": "10.0.50.10:5432", "weight": 1, "max_fails": 1, "fail_timeout": "10s", "max_conns": 0, "slow_start": "0", "backup": False}],
        }
    ]
    rp_state["layer4_servers"] = [
        {
            "name": "pg_listener",
            "resolver": "corp_dns",
            "upstream": "pg_cluster",
            "listen": {"address": "5432", "protocol": "tcp", "tls_enabled": False},
        }
    ]

    decl_dict = build_reverse_proxy_declaration(rp_state, fake_store)
    full_dict = compose_full_declaration(output_dict, decl_dict)

    parsed = upstream_v57.ConfigDeclaration.model_validate(full_dict)
    assert parsed.output.type == "nginxone"
    assert parsed.output.synchronous is False
    assert parsed.declaration.http.servers[0].locations[0].upstream == "http://app_backend_pool"
    assert parsed.declaration.layer4.servers[0].upstream == "pg_cluster"
