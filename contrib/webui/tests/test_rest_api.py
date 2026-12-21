"""End-to-end FastAPI REST API tests for Output Profiles, Reusable Profiles, and Deployments."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import RedisStore
from app.ui.apigw_view import default_apigw_state
from app.ui.profiles_view import SAMPLE_NJS_CODE, SAMPLE_WAF_POLICY_JSON
from app.ui.rplb_view import default_rplb_state
from app.ui.stream_view import default_stream_state
from tests.test_njs_checker import _write_mock_njs_bin


def test_healthz_and_initial_status(api_client: TestClient) -> None:
    r_health = api_client.get("/healthz")
    assert r_health.status_code == 200
    assert r_health.json()["target_api"] == "v5.7"

    r_status = api_client.get("/api/v1/status")
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["redis_connected"] is True
    assert body["counts"]["outputs"] == 0
    assert body["counts"]["deployments_total"] == 0


def test_output_profile_crud_and_declarative_endpoint(api_client: TestClient) -> None:
    create_resp = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "NIM Prod",
            "description": "Primary NIM",
            "output": {
                "type": "nms",
                "synchronous": True,
                "nms": {
                    "url": "https://nim.example.com",
                    "username": "admin",
                    "password": "secret",
                    "instancegroup": "edge-prod",
                    "synctime": 45,
                },
            },
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    output_id = created["id"]
    assert output_id

    # Retrieve declarative .output JSON directly
    decl_resp = api_client.get(f"/api/v1/outputs/{output_id}/declaration")
    assert decl_resp.status_code == 200
    out_json = decl_resp.json()
    assert out_json == {
        "type": "nms",
        "synchronous": True,
        "nms": {
            "url": "https://nim.example.com",
            "username": "admin",
            "password": "secret",
            "instancegroup": "edge-prod",
            "synctime": 45,
            "modules": [],
        },
    }

    # Wrapped variant
    wrapped = api_client.get(f"/api/v1/outputs/{output_id}/output?wrap=true")
    assert wrapped.status_code == 200
    assert "output" in wrapped.json()

    # Reject malformed output URL
    bad_resp = api_client.post(
        "/api/v1/outputs",
        json={"name": "Bad", "output": {"type": "nms", "nms": {"url": "not-a-url"}}},
    )
    assert bad_resp.status_code == 422


def test_reusable_profiles_and_deployments_full_generation(api_client: TestClient) -> None:
    # 1. Create Output Profile
    out_id = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "NGINX One EU",
            "output": {
                "type": "nginxone",
                "synchronous": True,
                "nginxone": {
                    "url": "https://console.nginxlab.net",
                    "namespace": "eu-west",
                    "token": "tok_123",
                    "configsyncgroup": "csg-apigw",
                    "synctime": 60,
                },
            },
        },
    ).json()["id"]

    # 2. Create all 5 core reusable profile types in Redis
    assert (
        api_client.post(
            "/api/v1/profiles/authentication",
            json={
                "subtype": "client",
                "data": {
                    "name": "jwt_users",
                    "type": "jwt",
                    "jwt": {"realm": "Users", "key": "https://idp.example.com/jwks.json", "jwt_type": "signed"},
                },
            },
        ).status_code
        == 201
    )
    assert (
        api_client.post(
            "/api/v1/profiles/authorization",
            json={
                "data": {
                    "name": "claim_readers",
                    "type": "jwt",
                    "jwt": {"claims": [{"name": "scope", "value": ["pets:read"], "errorcode": 403}]},
                }
            },
        ).status_code
        == 201
    )
    rl_created = api_client.post(
        "/api/v1/profiles/rate_limit",
        json={"data": {"name": "rl_100", "key": "$binary_remote_addr", "size": "10m", "rate": "100r/s"}},
    )
    assert rl_created.status_code == 201
    rl_id = rl_created.json()["id"]

    assert (
        api_client.post(
            "/api/v1/profiles/resolvers",
            json={"data": {"name": "dns_main", "address": "8.8.8.8", "valid": "5s", "ipv4": True, "ipv6": False, "timeout": "10s"}},
        ).status_code
        == 201
    )
    assert (
        api_client.post(
            "/api/v1/profiles/waf",
            json={
                "subtype": "policy",
                "data": {
                    "type": "app_protect",
                    "name": "strict_api_waf",
                    "active_tag": "v1",
                    "versions": [{"tag": "v1", "displayName": "v1", "contents": SAMPLE_WAF_POLICY_JSON}],
                },
            },
        ).status_code
        == 201
    )

    # 3. Save API Gateway Deployment referencing the Redis profiles
    agw_state = default_apigw_state()
    agw_state["resolver_profile"] = "dns_main"
    agw_state["authentication"] = {"client_profiles": ["jwt_users"], "enforce_on_paths": True, "paths": ["/pets"]}
    agw_state["authorization_rules"] = [{"profile": "claim_readers", "enforce_on_paths": True, "paths": ["/pets"]}]
    agw_state["rate_limit_rules"] = [{"profile": "rl_100", "httpcode": 429, "burst": 5, "delay": 0, "enforce_on_paths": False, "paths": []}]
    agw_state["location_waf"] = {"enabled": True, "policy": "strict_api_waf", "log_enabled": False}

    dep_resp = api_client.post(
        "/api/v1/deployments",
        json={
            "name": "Petstore Prod GW",
            "use_case": "api_gateway",
            "ui_state": agw_state,
        },
    )
    assert dep_resp.status_code == 201
    dep_id = dep_resp.json()["id"]

    # 4. Retrieve .declaration section only
    decl_only = api_client.get(f"/api/v1/deployments/{dep_id}/declaration")
    assert decl_only.status_code == 200
    decl_body = decl_only.json()
    assert "http" in decl_body
    assert "output" not in decl_body
    assert decl_body["http"]["rate_limit"][0]["rate"] == "100r/s"

    # 5. Update rate_limit profile in Redis and verify live resolution in full declaration
    upd_rl = api_client.put(
        f"/api/v1/profiles/rate_limit/{rl_id}",
        json={"data": {"name": "rl_100", "key": "$binary_remote_addr", "size": "20m", "rate": "250r/s"}},
    )
    assert upd_rl.status_code == 200

    # 6. Retrieve full-blown declarative JSON (query endpoint + path endpoint)
    full_q = api_client.get(f"/api/v1/declarations/full?output_id={out_id}&deployment_id={dep_id}")
    assert full_q.status_code == 200
    full_json = full_q.json()
    assert full_json["output"]["type"] == "nginxone"
    assert full_json["declaration"]["http"]["rate_limit"][0]["rate"] == "250r/s"

    full_p = api_client.get(f"/api/v1/deployments/{dep_id}/full/{out_id}")
    assert full_p.status_code == 200
    assert full_p.json() == full_json

    # 7. Save a Reverse Proxy / Load Balancer deployment too
    rp_resp = api_client.post(
        "/api/v1/deployments",
        json={
            "name": "Core Web LB",
            "use_case": "reverse_proxy",
            "ui_state": default_rplb_state(),
        },
    )
    assert rp_resp.status_code == 201
    rp_id = rp_resp.json()["id"]

    full_rp = api_client.get(f"/api/v1/declarations/full?output_id={out_id}&deployment_id={rp_id}")
    assert full_rp.status_code == 200
    assert full_rp.json()["declaration"]["http"]["upstreams"][0]["name"] == "app_backend_pool"

    # 8. Save a dedicated Stream (TCP / UDP) deployment
    st_resp = api_client.post(
        "/api/v1/deployments",
        json={
            "name": "Core TCP/UDP Stream",
            "use_case": "stream",
            "ui_state": default_stream_state(),
        },
    )
    assert st_resp.status_code == 201
    st_id = st_resp.json()["id"]

    full_st = api_client.get(f"/api/v1/declarations/full?output_id={out_id}&deployment_id={st_id}")
    assert full_st.status_code == 200
    assert full_st.json()["declaration"]["layer4"]["upstreams"][0]["name"] == "postgres_tcp_pool"

    # 9. Verify summary counts
    status = api_client.get("/api/v1/status").json()
    assert status["counts"]["outputs"] == 1
    assert status["counts"]["profiles_total"] == 5
    assert status["counts"]["deployments_total"] == 3
    assert status["counts"]["deployments_api_gateway"] == 1
    assert status["counts"]["deployments_reverse_proxy"] == 1
    assert status["counts"]["deployments_stream"] == 1

    # 10. Create an NGINX JavaScript (njs) profile via REST API and attach to Reverse Proxy
    njs_resp = api_client.post(
        "/api/v1/profiles/njs",
        json={"data": {"name": "njs_hello", "file": {"content": SAMPLE_NJS_CODE}}},
    )
    assert njs_resp.status_code == 201
    rp_njs_state = default_rplb_state()
    rp_njs_state["http_servers"][0]["locations"][0]["njs"] = [
        {"type": "js_content", "profile": "njs_hello", "function": "njsSetContent"}
    ]
    rp_njs_dep = api_client.post(
        "/api/v1/deployments",
        json={"name": "NJS Web LB", "use_case": "reverse_proxy", "ui_state": rp_njs_state},
    )
    assert rp_njs_dep.status_code == 201
    rp_njs_full = api_client.get(
        f"/api/v1/declarations/full?output_id={out_id}&deployment_id={rp_njs_dep.json()['id']}"
    ).json()
    assert "ngx_http_js_module" in rp_njs_full["output"]["nginxone"]["modules"]
    assert rp_njs_full["declaration"]["http"]["njs_profiles"][0]["name"] == "njs_hello"
    assert rp_njs_full["declaration"]["http"]["servers"][0]["locations"][0]["njs"][0] == {
        "hook": {"type": "js_content"},
        "profile": "njs_hello",
        "function": "njsSetContent",
    }


def test_njs_cli_check_rest_endpoints(fake_store: RedisStore, tmp_path: Path) -> None:
    mock_bin = _write_mock_njs_bin(tmp_path)
    cfg = Settings(
        redis_host="fake-redis",
        redis_port=6379,
        redis_key_prefix="test:ndapi:njs:check",
        dapi_base_url="http://localhost:5000",
        njs_bin=mock_bin,
    )
    store_with_njs = RedisStore(settings=cfg, client=fake_store.client)
    client = TestClient(create_app(settings=cfg, store=store_with_njs, mount_ui=False))

    # 1. Direct /api/v1/njs/check on inline JS
    direct = client.post(
        "/api/v1/njs/check",
        json={
            "source_type": "inline",
            "content": SAMPLE_NJS_CODE,
            "profile_name": "edge_js",
            "expression": "mod.njsSetVariable({ uri: '/orders' })",
        },
    )
    assert direct.status_code == 200
    d_body = direct.json()
    assert d_body["valid"] is True
    assert d_body["exports"] == ["njsSetVariable", "njsSetContent"]
    assert d_body["expression_output"] == "Variable_set_by_javascript - URI /orders"

    # 2. Save an njs profile and run /api/v1/profiles/njs/{profile_id}/check
    created = client.post(
        "/api/v1/profiles/njs",
        json={"data": {"name": "saved_njs_mod", "file": {"content": SAMPLE_NJS_CODE}}},
    )
    assert created.status_code == 201
    pid = created.json()["id"]

    checked = client.post(f"/api/v1/profiles/njs/{pid}/check?disassemble=true")
    assert checked.status_code == 200
    c_body = checked.json()
    assert c_body["valid"] is True
    assert "00000 FUNCTION" in c_body["stdout"]


def test_delete_referenced_objects_has_no_invalid_management_fields(api_client: TestClient) -> None:
    out_id = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "NIM Ref Check",
            "output": {"type": "nms", "nms": {"url": "https://nim.example.com", "instancegroup": "ig-ref"}},
        },
    ).json()["id"]

    rl_resp = api_client.post(
        "/api/v1/profiles/rate_limit",
        json={"data": {"name": "rl_shared", "key": "$binary_remote_addr", "size": "10m", "rate": "50r/s"}},
    )
    assert rl_resp.status_code == 201
    rl_id = rl_resp.json()["id"]

    agw_state = default_apigw_state()
    agw_state["rate_limit_rules"] = [
        {"profile": rl_id, "httpcode": 429, "burst": 5, "delay": 0, "enforce_on_paths": False, "paths": []}
    ]
    dep_resp = api_client.post(
        "/api/v1/deployments",
        json={"name": "GW Dependent", "use_case": "api_gateway", "ui_state": agw_state},
    )
    assert dep_resp.status_code == 201
    dep_id = dep_resp.json()["id"]
    assert "invalid" not in dep_resp.json()
    assert "invalid_reasons" not in dep_resp.json()

    comp_resp = api_client.post(
        "/api/v1/compositions",
        json={"name": "Prod Full Composer", "output_id": out_id, "deployment_id": dep_id},
    )
    assert comp_resp.status_code == 201
    comp_id = comp_resp.json()["id"]
    assert "invalid" not in comp_resp.json()
    assert "invalid_reasons" not in comp_resp.json()

    st_counts = api_client.get("/api/v1/status").json()["counts"]
    assert "deployments_invalid_total" not in st_counts
    assert "deployments_api_gateway_invalid" not in st_counts
    assert "compositions_invalid" not in st_counts

    # Deleting rl_shared and GW Dependent leaves zero invalid/invalid_reasons flags anywhere
    assert api_client.delete(f"/api/v1/profiles/rate_limit/{rl_id}").status_code == 200
    dep_after = api_client.get(f"/api/v1/deployments/{dep_id}").json()
    assert "invalid" not in dep_after
    assert "invalid_reasons" not in dep_after

    assert api_client.delete(f"/api/v1/deployments/{dep_id}").status_code == 200
    comp_after = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert "invalid" not in comp_after
    assert "invalid_reasons" not in comp_after


def test_renaming_profile_and_deployment_cascades_across_references(api_client: TestClient) -> None:
    import uuid

    out_id = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "NIM Cascade Out",
            "output": {"type": "nms", "nms": {"url": "https://nim.example.com", "instancegroup": "ig-casc"}},
        },
    ).json()["id"]
    assert str(uuid.UUID(out_id)) == out_id

    rl_id = api_client.post(
        "/api/v1/profiles/rate_limit",
        json={"data": {"name": "rl_old_name", "key": "$binary_remote_addr", "size": "10m", "rate": "30r/s"}},
    ).json()["id"]
    assert str(uuid.UUID(rl_id)) == rl_id

    agw_s = default_apigw_state()
    agw_s["rate_limit_rules"] = [
        {"profile": rl_id, "httpcode": 429, "burst": 5, "delay": 0, "enforce_on_paths": False, "paths": []}
    ]
    dep_id = api_client.post(
        "/api/v1/deployments",
        json={"name": "GW Old Name", "use_case": "api_gateway", "ui_state": agw_s},
    ).json()["id"]
    assert str(uuid.UUID(dep_id)) == dep_id

    comp_id = api_client.post(
        "/api/v1/compositions",
        json={"name": "Composer Cascade", "output_id": out_id, "deployment_id": dep_id},
    ).json()["id"]
    assert str(uuid.UUID(comp_id)) == comp_id
    comp_init = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert comp_init["output_id"] == out_id
    assert comp_init["deployment_id"] == dep_id
    assert "deployment_name" not in comp_init
    assert "output_name" not in comp_init

    # 1. Rename profile rl_old_name -> rl_new_name and verify deployment ui_state keeps rl_id UUID while declaration compiles rl_new_name
    ren_prof = api_client.put(
        f"/api/v1/profiles/rate_limit/{rl_id}",
        json={
            "description": "Updated rate-limit description",
            "data": {"name": "rl_new_name", "key": "$binary_remote_addr", "size": "10m", "rate": "60r/s"},
        },
    )
    assert ren_prof.status_code == 200
    dep_updated = api_client.get(f"/api/v1/deployments/{dep_id}").json()
    assert dep_updated["ui_state"]["rate_limit_rules"][0]["profile"] == rl_id
    assert dep_updated["declaration"]["http"]["rate_limit"][0]["name"] == "rl_new_name"
    assert (
        dep_updated["declaration"]["http"]["servers"][0]["locations"][0]["apigateway"]["rate_limit"][0]["profile"]
        == "rl_new_name"
    )

    # 2. Rename deployment GW Old Name -> GW New Name and Output NIM Cascade Out -> NIM New Name without breaking Full Composer UUID links
    ren_dep = api_client.put(
        f"/api/v1/deployments/{dep_id}",
        json={
            "name": "GW New Name",
            "description": "Updated deployment description",
            "use_case": "api_gateway",
            "ui_state": dep_updated["ui_state"],
        },
    )
    assert ren_dep.status_code == 200
    ren_out = api_client.put(
        f"/api/v1/outputs/{out_id}",
        json={
            "name": "NIM New Name",
            "description": "Updated output description",
            "output": {"type": "nms", "nms": {"url": "https://nim-v2.example.com", "instancegroup": "ig-casc"}},
        },
    )
    assert ren_out.status_code == 200
    comp_after = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert comp_after["output_id"] == out_id
    assert comp_after["deployment_id"] == dep_id
    full_decl = api_client.get(f"/api/v1/compositions/{comp_id}/declaration").json()
    assert full_decl["output"]["nms"]["url"] == "https://nim-v2.example.com"
    assert full_decl["declaration"]["http"]["rate_limit"][0]["name"] == "rl_new_name"


def test_universal_uuid_identity_and_rename_description_independence_across_all_six_families(
    api_client: TestClient,
) -> None:
    """Verify every created object across all 6 families receives a valid RFC 4122 UUID, all cross-object
    references store UUIDs (including profile-to-profile SoT auth, deployment-to-profile, composer-to-output/deployment/license,
    and git_sync-to-github_profile), and renaming or changing descriptions on any object never breaks dependencies."""
    import uuid

    from app.license_inspector import build_sample_nginx_license_jwt

    # 1. Source of Truth (GitHub Profile)
    gh = api_client.post(
        "/api/v1/github/profiles",
        json={
            "name": "GitOps Primary",
            "description": "Initial GitOps repo",
            "enabled": False,
            "organization": "f5-org",
            "repository": "nginx-repo",
            "pat": "",
            "branch": "main",
        },
    ).json()
    gh_id = gh["id"]
    assert str(uuid.UUID(gh_id)) == gh_id

    # 2. Output Profile
    out = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "Prod Output v1",
            "description": "Output desc v1",
            "output": {"type": "nms", "nms": {"url": "https://nim1.example.com", "instancegroup": "ig1"}},
        },
    ).json()
    out_id = out["id"]
    assert str(uuid.UUID(out_id)) == out_id

    # 3. NGINX License (Redis-only)
    sample_jwt = build_sample_nginx_license_jwt(f5_sat=1893456000)
    lic = api_client.post(
        "/api/v1/licenses",
        json={
            "name": "License v1",
            "description": "License desc v1",
            "data": {"endpoint": "product.connect.nginx.com", "token": sample_jwt},
        },
    ).json()
    lic_id = lic["id"]
    assert str(uuid.UUID(lic_id)) == lic_id

    # 4. Profiles (Server Auth + NJS profile referencing Server Auth by UUID + DNS Resolver)
    sauth = api_client.post(
        "/api/v1/profiles/authentication",
        json={
            "subtype": "server",
            "description": "GitOps token v1",
            "data": {"name": "git_token_v1", "type": "token", "token": {"type": "bearer", "token": "sec-123"}},
        },
    ).json()
    sauth_id = sauth["id"]
    assert str(uuid.UUID(sauth_id)) == sauth_id

    njs = api_client.post(
        "/api/v1/profiles/njs",
        json={
            "description": "Remote njs v1",
            "data": {
                "name": "edge_js_v1",
                "file": {
                    "content": "https://gitops.example.com/edge.js",
                    "authentication": [{"profile": "git_token_v1"}],
                },
            },
        },
    ).json()
    njs_id = njs["id"]
    assert str(uuid.UUID(njs_id)) == njs_id
    assert njs["ui_meta"]["server_auth_id"] == sauth_id

    dns = api_client.post(
        "/api/v1/profiles/resolvers",
        json={
            "description": "Resolver v1",
            "data": {"name": "dns_v1", "address": "1.1.1.1", "valid": "10s", "ipv4": True, "ipv6": False, "timeout": "10s"},
        },
    ).json()
    dns_id = dns["id"]
    assert str(uuid.UUID(dns_id)) == dns_id

    # 5. Deployment referencing DNS + NJS by UUID
    agw_s = default_apigw_state()
    agw_s["resolver_profile"] = dns_id
    agw_s["http_njs"] = [
        {"profile": njs_id, "function": "onReq", "type": "js_set", "variable": "$edge_v"}
    ]
    dep = api_client.post(
        "/api/v1/deployments",
        json={
            "name": "Edge GW v1",
            "description": "Dep desc v1",
            "use_case": "api_gateway",
            "ui_state": agw_s,
        },
    ).json()
    dep_id = dep["id"]
    assert str(uuid.UUID(dep_id)) == dep_id
    assert dep["ui_state"]["resolver_profile"] == dns_id
    assert dep["ui_state"]["http_njs"][0]["profile"] == njs_id

    # 6. Full Composer referencing Output UUID + Deployment UUID + License UUID
    comp = api_client.post(
        "/api/v1/compositions",
        json={
            "name": "Full Bundle v1",
            "description": "Comp desc v1",
            "output_id": out_id,
            "deployment_id": dep_id,
            "license_id": lic_id,
        },
    ).json()
    comp_id = comp["id"]
    assert str(uuid.UUID(comp_id)) == comp_id
    assert comp["output_id"] == out_id
    assert comp["deployment_id"] == dep_id
    assert comp["license_id"] == lic_id

    # Rename & change descriptions on ALL 6 objects -> zero broken dependencies!
    assert api_client.put(
        f"/api/v1/github/profiles/{gh_id}",
        json={
            "name": "GitOps Renamed",
            "description": "Updated GitOps desc",
            "enabled": False,
            "organization": "f5-org",
            "repository": "nginx-repo",
            "pat": "",
            "branch": "main",
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/outputs/{out_id}",
        json={
            "name": "Prod Output v2",
            "description": "Output desc v2",
            "output": {"type": "nms", "nms": {"url": "https://nim2.example.com", "instancegroup": "ig2"}},
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/licenses/{lic_id}",
        json={
            "name": "License v2",
            "description": "License desc v2",
            "data": {"endpoint": "product.connect.nginx.com", "token": sample_jwt},
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/profiles/authentication/{sauth_id}",
        json={
            "subtype": "server",
            "description": "GitOps token v2",
            "data": {"name": "git_token_v2", "type": "token", "token": {"type": "bearer", "token": "sec-456"}},
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/profiles/njs/{njs_id}",
        json={
            "description": "Remote njs v2",
            "ui_meta": {"server_auth_id": sauth_id},
            "data": {"name": "edge_js_v2", "file": {"content": "https://gitops.example.com/edge.js"}},
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/profiles/resolvers/{dns_id}",
        json={
            "description": "Resolver v2",
            "data": {"name": "dns_v2", "address": "8.8.8.8", "valid": "15s", "ipv4": True, "ipv6": False, "timeout": "10s"},
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/deployments/{dep_id}",
        json={
            "name": "Edge GW v2",
            "description": "Dep desc v2",
            "use_case": "api_gateway",
            "ui_state": agw_s,
        },
    ).status_code == 200
    assert api_client.put(
        f"/api/v1/compositions/{comp_id}",
        json={
            "name": "Full Bundle v2",
            "description": "Comp desc v2",
            "output_id": out_id,
            "deployment_id": dep_id,
            "license_id": lic_id,
        },
    ).status_code == 200

    # Assemble full declaration -> reflects all renamed v5.7 identifiers seamlessly!
    assembled = api_client.get(f"/api/v1/compositions/{comp_id}/declaration")
    assert assembled.status_code == 200
    body = assembled.json()
    assert body["output"]["nms"]["url"] == "https://nim2.example.com"
    assert body["output"]["license"]["token"] == sample_jwt
    assert body["declaration"]["resolvers"][0]["name"] == "dns_v2"
    assert body["declaration"]["authentication"]["server"][0]["name"] == "git_token_v2"
    assert body["declaration"]["http"]["njs_profiles"][0]["name"] == "edge_js_v2"
    assert (
        body["declaration"]["http"]["njs_profiles"][0]["file"]["authentication"][0]["profile"]
        == "git_token_v2"
    )
    assert body["declaration"]["http"]["njs"][0]["profile"] == "edge_js_v2"
