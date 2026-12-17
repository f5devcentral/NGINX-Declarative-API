"""Tests for v5.7 builder & cross-validation against upstream src/V5_7_NginxConfigDeclaration.py."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

from app.builder import (
    build_and_validate_output,
    build_api_gateway_declaration,
    build_reverse_proxy_declaration,
    build_sot_auth_headers,
    build_stream_declaration,
    compose_full_declaration,
    parse_waf_log_profile_json,
    validate_reusable_profile,
)
from app.store import RedisStore
from app.ui.apigw_view import default_apigw_state
from app.ui.profiles_view import (
    SAMPLE_NJS_CODE,
    SAMPLE_PEM_CERT,
    SAMPLE_PEM_KEY,
    SAMPLE_WAF_LOG_PROFILE_JSON,
    SAMPLE_WAF_POLICY_JSON,
)
from app.ui.rplb_view import default_rplb_state
from app.ui.stream_view import default_stream_state

# Import upstream v5.7 Pydantic ConfigDeclaration from repo src/ to prove 100% fidelity
REPO_SRC = Path(__file__).resolve().parents[3] / "src"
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
            {"type": "certificate", "name": "edge_cert", "contents": SAMPLE_PEM_CERT},
        ),
        (
            "certificates",
            "key",
            {"type": "key", "name": "edge_key", "contents": SAMPLE_PEM_KEY},
        ),
        (
            "logging",
            "http",
            {
                "name": "http_json_log",
                "scope": "http",
                "log": {
                    "access": {"destination": "/var/log/nginx/http-json.log", "format": "http_json_fmt", "condition": "$loggable"},
                    "error": {"destination": "/var/log/nginx/http-error.log", "level": "warn"},
                },
                "logformat": {
                    "name": "http_json_fmt",
                    "escape": "json",
                    "format": '{"remote":"$remote_addr","req":"$request","status":"$status"}',
                },
            },
        ),
        (
            "logging",
            "stream",
            {
                "name": "stream_audit_log",
                "scope": "stream",
                "log": {
                    "access": {"destination": "/var/log/nginx/stream-audit.log", "format": "stream_audit_fmt"},
                    "error": {"destination": "/var/log/nginx/stream-error.log", "level": "notice"},
                },
                "logformat": {
                    "name": "stream_audit_fmt",
                    "escape": "default",
                    "format": "$remote_addr [$time_local] $protocol $status $bytes_sent $bytes_received $session_time",
                },
            },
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
    agw_state["server_log_profile"] = "http_json_log"
    agw_state["apigw_log_profile"] = "http_json_log"

    decl_dict = build_api_gateway_declaration(agw_state, fake_store)
    full_dict = compose_full_declaration(output_dict, decl_dict)

    # Inline OpenAPI specs must not emit source-of-truth authentication even if stale state has openapi_server_auth_profile
    parsed = upstream_v57.ConfigDeclaration.model_validate(full_dict)
    assert parsed.output.type == "nms"
    assert len(parsed.declaration.resolvers) == 1
    assert len(parsed.declaration.authentication.client) == 1
    assert len(parsed.declaration.authentication.server) == 0
    assert parsed.declaration.http.servers[0].locations[0].apigateway.openapi_schema.authentication == []
    assert len(parsed.declaration.authorization) == 1
    assert len(parsed.declaration.http.policies) == 1
    assert len(parsed.declaration.http.log_profiles) == 1
    assert len(parsed.declaration.http.rate_limit) == 1
    assert len(parsed.declaration.http.logformats) == 1
    assert parsed.declaration.http.servers[0].log.access.format == "http_json_fmt"
    assert parsed.declaration.http.servers[0].locations[0].apigateway.log.error.level == "warn"
    assert parsed.declaration.http.servers[0].locations[0].apigateway.api_gateway.enforce_bodies is True

    # Remote GitOps OpenAPI URL attaches the selected Source-of-Truth Auth Profile
    agw_remote = copy.deepcopy(agw_state)
    agw_remote["openapi_source_type"] = "url"
    agw_remote["openapi_content"] = "https://petstore3.swagger.io/api/v3/openapi.json"
    remote_decl = build_api_gateway_declaration(agw_remote, fake_store)
    parsed_remote = upstream_v57.ConfigDeclaration.model_validate(compose_full_declaration(output_dict, remote_decl))
    assert len(parsed_remote.declaration.authentication.server) == 1
    assert parsed_remote.declaration.http.servers[0].locations[0].apigateway.openapi_schema.authentication[0].profile == "gitops_bearer"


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


def test_waf_log_profile_json_and_tls_sot_with_server_auth(fake_store: RedisStore) -> None:
    # 1. Native F5 WAF Log Profile JSON parsing
    parsed_lp = parse_waf_log_profile_json(SAMPLE_WAF_LOG_PROFILE_JSON, fallback_name="sec_log_custom")
    assert parsed_lp["type"] == "app_protect"
    assert parsed_lp["app_protect"]["name"] == "sec_log_custom"
    assert parsed_lp["app_protect"]["type"] == "blocked"
    assert parsed_lp["app_protect"]["format"] == "default"

    # 2. Upstream/SoT Auth headers builder
    hdrs = build_sot_auth_headers(
        {"name": "sot_tok", "type": "token", "token": {"type": "bearer", "token": "abc-123"}}
    )
    assert hdrs == {"Authorization": "Bearer abc-123"}

    # 3. TLS Certificate from Source-of-Truth URL with Upstream/SoT Authentication profile
    _, s_sub, s_clean = validate_reusable_profile(
        "authentication",
        "server",
        {"name": "vault_sot_auth", "type": "token", "token": {"type": "bearer", "token": "vault-tok"}},
    )
    fake_store.save_profile("authentication", "vault_sot_auth", s_clean, subtype=s_sub)

    for kind, cname, url in [
        ("certificate", "sot_cert", "https://vault.example.com/pki/edge.crt"),
        ("key", "sot_key", "https://vault.example.com/pki/edge.key"),
    ]:
        p_name, c_sub, c_clean = validate_reusable_profile(
            "certificates",
            kind,
            {
                "type": kind,
                "name": cname,
                "contents": {"content": url, "authentication": [{"profile": "vault_sot_auth"}]},
            },
        )
        assert c_clean["contents"]["authentication"] == [{"profile": "vault_sot_auth"}]
        fake_store.save_profile("certificates", p_name, c_clean, subtype=c_sub)

    agw_state = default_apigw_state()
    agw_state["listen"].update({"tls_enabled": True, "certificate": "sot_cert", "key": "sot_key", "address": "443"})
    decl_dict = build_api_gateway_declaration(agw_state, fake_store)
    upstream_v57.Declaration.model_validate(decl_dict)
    # Referenced SoT authentication profile is automatically bundled into .declaration.authentication.server
    assert decl_dict["authentication"]["server"][0]["name"] == "vault_sot_auth"
    assert len(decl_dict["certificates"]) == 2


def test_stream_tcp_and_udp_deployment_matches_upstream_v57(fake_store: RedisStore) -> None:
    _seed_all_reusable_profiles(fake_store)

    output_dict = build_and_validate_output(
        {
            "type": "nms",
            "synchronous": True,
            "nms": {
                "url": "https://nim.example.com",
                "username": "admin",
                "password": "secret",
                "instancegroup": "stream-edge",
                "synctime": 0,
                "modules": ["ngx_stream_js_module"],
            },
        }
    )

    st = default_stream_state()
    st["layer4_upstreams"][0]["resolver"] = "corp_dns"
    st["layer4_upstreams"][0]["snippet_mode"] = "inline"
    st["layer4_servers"][0]["resolver"] = "corp_dns"
    st["layer4_servers"][0]["log_profile"] = "stream_audit_log"
    st["layer4_servers"][0]["listen"].update(
        {
            "tls_enabled": True,
            "certificate": "edge_cert",
            "key": "edge_key",
            "protocols": ["TLSv1.2", "TLSv1.3"],
            "ciphers": "HIGH:!aNULL:!MD5",
        }
    )
    st["layer4_servers"][1]["log_profile"] = "stream_audit_log"
    st["layer4_servers"][1]["snippet_mode"] = "inline"
    st["logformats"] = [
        {
            "name": "stream_json_fmt",
            "escape": "json",
            "format": '{"client":"$remote_addr","proto":"$protocol","status":"$status"}',
        }
    ]

    decl_dict = build_stream_declaration(st, fake_store)
    full_dict = compose_full_declaration(output_dict, decl_dict)

    parsed = upstream_v57.ConfigDeclaration.model_validate(full_dict)
    assert parsed.output.nms.synctime == 0
    assert len(parsed.declaration.layer4.upstreams) == 2
    assert len(parsed.declaration.layer4.servers) == 2
    assert parsed.declaration.layer4.servers[0].listen.protocol == "tcp"
    assert parsed.declaration.layer4.servers[0].listen.tls.certificate == "edge_cert"
    assert parsed.declaration.layer4.servers[1].listen.protocol == "udp"
    assert parsed.declaration.layer4.servers[0].log.access.format == "stream_audit_fmt"
    assert parsed.declaration.layer4.servers[0].log.error.level == "notice"
    assert parsed.declaration.layer4.servers[1].log.access.destination == "/var/log/nginx/stream-audit.log"
    assert {lf.name for lf in parsed.declaration.layer4.logformats} == {"stream_audit_fmt", "stream_json_fmt"}


def test_njs_profiles_and_all_six_hooks_match_upstream_v57(fake_store: RedisStore) -> None:
    """Verify inline & SoT njs_profiles, all 6 hook types across http/server/location scopes, and auto ngx_http_js_module."""
    _seed_all_reusable_profiles(fake_store)

    # 1. Inline njs profile (auto Base64-encoded)
    n1_name, n1_sub, n1_clean = validate_reusable_profile(
        "njs",
        "njs",
        {"name": "njs_edge_inline", "file": {"content": SAMPLE_NJS_CODE}},
    )
    assert n1_sub == "njs"
    assert not n1_clean["file"]["content"].startswith("function ")
    fake_store.save_profile("njs", n1_name, n1_clean, subtype=n1_sub)

    # 2. Remote Source-of-Truth njs profile referencing Upstream/SoT Auth ('gitops_bearer')
    n2_name, n2_sub, n2_clean = validate_reusable_profile(
        "njs",
        "njs",
        {
            "name": "njs_remote_sot",
            "file": {
                "content": "https://gitops.example.com/njs/filters.js",
                "authentication": [{"profile": "gitops_bearer"}],
            },
        },
    )
    assert n2_clean["file"]["authentication"] == [{"profile": "gitops_bearer"}]
    fake_store.save_profile("njs", n2_name, n2_clean, subtype=n2_sub)

    # 3. Output profile WITHOUT ngx_http_js_module explicitly listed -> compose_full_declaration auto-injects it
    output_dict = build_and_validate_output(
        {
            "type": "nms",
            "synchronous": True,
            "nms": {
                "url": "https://nim.example.com",
                "username": "admin",
                "password": "secret",
                "instancegroup": "njs-prod",
                "synctime": 0,
                "modules": [],
            },
        }
    )

    # 4. Reverse Proxy with http, server, and all 6 location njs hooks
    rp_state = default_rplb_state()
    rp_state["http_njs"] = [
        {"type": "js_set", "profile": "njs_edge_inline", "function": "njsSetVariable", "variable": "httpVarNoDollar"},
        {"type": "js_preload_object", "profile": "njs_edge_inline", "function": "globalCfg", "preload_file": "/etc/nginx/cfg.json"},
    ]
    rp_state["http_servers"][0]["njs"] = [
        {"type": "js_set", "profile": "njs_edge_inline", "function": "njsSetVariable", "variable": "$serverVarSetByNjs"},
        {"type": "js_preload_object", "profile": "njs_remote_sot", "function": "srvCfg", "preload_file": "/etc/nginx/srv.json"},
    ]
    rp_state["http_servers"][0]["locations"][0]["njs"] = [
        {"type": "js_content", "profile": "njs_edge_inline", "function": "njsSetContent"},
        {"type": "js_header_filter", "profile": "njs_remote_sot", "function": "injectHeaders"},
        {"type": "js_body_filter", "profile": "njs_remote_sot", "function": "transformBody", "buffer_type": "string"},
        {
            "type": "js_periodic",
            "profile": "njs_edge_inline",
            "function": "refreshCache",
            "interval": "10s",
            "jitter": 2,
            "worker_affinity": "0101",
        },
        {"type": "js_set", "profile": "njs_edge_inline", "function": "njsSetVariable", "variable": "$locVar"},
        {"type": "js_preload_object", "profile": "njs_edge_inline", "function": "locCfg", "preload_file": "/etc/nginx/loc.json"},
    ]

    rp_decl = build_reverse_proxy_declaration(rp_state, fake_store)
    rp_full = compose_full_declaration(output_dict, rp_decl)

    parsed_rp = upstream_v57.ConfigDeclaration.model_validate(rp_full)
    assert "ngx_http_js_module" in parsed_rp.output.nms.modules
    assert {p.name for p in parsed_rp.declaration.http.njs_profiles} == {"njs_edge_inline", "njs_remote_sot"}
    assert parsed_rp.declaration.authentication.server[0].name == "gitops_bearer"
    assert parsed_rp.declaration.http.njs[0].hook.js_set.variable == "$httpVarNoDollar"
    assert parsed_rp.declaration.http.njs[1].hook.js_preload_object.file == "/etc/nginx/cfg.json"
    assert len(parsed_rp.declaration.http.servers[0].njs) == 2
    loc_hooks = parsed_rp.declaration.http.servers[0].locations[0].njs
    assert [h.hook.type for h in loc_hooks] == [
        "js_content",
        "js_header_filter",
        "js_body_filter",
        "js_periodic",
        "js_set",
        "js_preload_object",
    ]
    assert loc_hooks[2].hook.js_body_filter.buffer_type == "string"
    assert loc_hooks[3].hook.js_periodic.interval == "10s"
    assert loc_hooks[3].hook.js_periodic.jitter == 2
    assert loc_hooks[3].hook.js_periodic.worker_affinity == "0101"

    # 5. API Gateway deployment with http, server, and location njs hooks
    agw_state = default_apigw_state()
    agw_state["http_njs"] = [{"type": "js_set", "profile": "njs_edge_inline", "function": "njsSetVariable", "variable": "$agwHttpVar"}]
    agw_state["server_njs"] = [{"type": "js_set", "profile": "njs_edge_inline", "function": "njsSetVariable", "variable": "$agwSrvVar"}]
    agw_state["location_njs"] = [{"type": "js_header_filter", "profile": "njs_remote_sot", "function": "injectHeaders"}]
    agw_decl = build_api_gateway_declaration(agw_state, fake_store)
    parsed_agw = upstream_v57.ConfigDeclaration.model_validate(compose_full_declaration(output_dict, agw_decl))
    assert parsed_agw.declaration.http.njs[0].hook.js_set.variable == "$agwHttpVar"
    assert parsed_agw.declaration.http.servers[0].njs[0].hook.js_set.variable == "$agwSrvVar"
    assert parsed_agw.declaration.http.servers[0].locations[0].njs[0].hook.type == "js_header_filter"
