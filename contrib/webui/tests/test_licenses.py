"""Unit, REST API, and GitHub-isolation tests for NGINX Licenses (.output.license)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import fakeredis
import httpx
from fastapi.testclient import TestClient

from app.builder import build_api_gateway_declaration
from app.config import get_settings
from app.github_sync import (
    list_push_candidates_for_github_profile,
    pull_github_profile_to_redis,
    push_redis_changes_to_github,
    set_github_http_transport_for_tests,
)
from app.license_inspector import build_sample_nginx_license_jwt, inspect_nginx_license_jwt
from app.schemas_v57 import ConfigDeclaration
from app.store import RedisStore
from app.ui.apigw_view import default_apigw_state
from tests.test_github_sync import InMemoryGitHubServer


def test_inspect_nginx_license_jwt_f5_sat_expiration_and_claims() -> None:
    """Verify decoding ``split('.')[1] | @base64d | fromjson`` and ``f5_sat`` expiration date."""
    sample_jwt = build_sample_nginx_license_jwt(
        sub="FNI-97xxxde-b93a-4465-b07b-514a0xxxx058",
        iat=1726784928,
        iss="F5 Inc.",
        aud="urn: f5:teem",
        jti="8axxxx270-76d6-11ef-9d89-e959a8xxxx65",
        f5_order_type="paid",
        f5_sat=1783900800,
    )

    # 1. Valid future token relative to 2026-01-01 UTC -> Mon, 13 Jul 2026 00:00:00 UTC (@1783900800)
    res_valid = inspect_nginx_license_jwt(
        f"  \n{sample_jwt[:32]}\n{sample_jwt[32:]}\n ",
        now=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert res_valid["has_token"] is True
    assert res_valid["valid_jwt"] is True
    assert res_valid["expiration_claim"] == "f5_sat"
    assert res_valid["expiration_epoch"] == 1783900800
    assert res_valid["expiration_date"] == "Mon, 13 Jul 2026 00:00:00 UTC"
    assert res_valid["issued_at_epoch"] == 1726784928
    assert res_valid["sub"] == "FNI-97xxxde-b93a-4465-b07b-514a0xxxx058"
    assert res_valid["iss"] == "F5 Inc."
    assert res_valid["aud"] == "urn: f5:teem"
    assert res_valid["jti"] == "8axxxx270-76d6-11ef-9d89-e959a8xxxx65"
    assert res_valid["f5_order_type"] == "paid"
    assert res_valid["expiry_status"] == "valid"
    assert res_valid["days_remaining"] == 193

    # 2. Expiring within 15 days (2026-07-05 UTC -> 8 days left)
    res_soon = inspect_nginx_license_jwt(
        sample_jwt,
        now=datetime(2026, 7, 5, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert res_soon["expiry_status"] == "expiring_soon"
    assert res_soon["days_remaining"] == 8

    # 3. Expired token (2026-12-18 UTC)
    res_exp = inspect_nginx_license_jwt(
        sample_jwt,
        now=datetime(2026, 12, 18, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert res_exp["expiry_status"] == "expired"
    assert res_exp["days_remaining"] < 0

    # 4. Empty token is allowed (preserves existing /etc/nginx/license.jwt on instance)
    res_empty = inspect_nginx_license_jwt("   ")
    assert res_empty["has_token"] is False
    assert res_empty["valid_jwt"] is True

    # 5. Malformed non-empty JWT is flagged invalid
    res_bad = inspect_nginx_license_jwt("not-a-valid-jwt")
    assert res_bad["has_token"] is True
    assert res_bad["valid_jwt"] is False
    assert "3 dot-separated segments" in res_bad["error"]


def test_licenses_rest_api_composer_injection_rename_and_delete(api_client: TestClient) -> None:
    """Verify NGINX License CRUD, Full Composer reference by name (no raw JWT in Composer record),
    .output.license injection, cascading rename, and delete invalidation."""
    secret_jwt = build_sample_nginx_license_jwt(f5_sat=1893456000)

    # Inspect endpoint
    insp = api_client.post("/api/v1/licenses/inspect", json={"token": secret_jwt})
    assert insp.status_code == 200
    assert insp.json()["expiration_epoch"] == 1893456000

    # Reject malformed JWT
    bad_lic = api_client.post(
        "/api/v1/licenses",
        json={"name": "Broken License", "data": {"token": "corrupted.jwt"}},
    )
    assert bad_lic.status_code == 422

    # Create valid NGINX License with all .output.license fields
    lic_resp = api_client.post(
        "/api/v1/licenses",
        json={
            "name": "Prod NGINX Plus Subscription",
            "description": "Primary production R33+ license",
            "data": {
                "endpoint": "nim-licensing.corp.internal:443",
                "token": secret_jwt,
                "ssl_verify": False,
                "grace_period": True,
                "proxy": "proxy.corp.internal:3128",
                "proxy_username": "svc-nginx",
                "proxy_password": "proxy-secret-pw",
            },
        },
    )
    assert lic_resp.status_code == 201
    lic_id = lic_resp.json()["id"]
    assert "git_sync" not in lic_resp.json()

    # Verify standalone .output.license snippet endpoint
    lic_decl = api_client.get(f"/api/v1/licenses/{lic_id}/declaration")
    assert lic_decl.status_code == 200
    assert lic_decl.json() == {
        "endpoint": "nim-licensing.corp.internal:443",
        "token": secret_jwt,
        "ssl_verify": False,
        "grace_period": True,
        "proxy": "proxy.corp.internal:3128",
        "proxy_username": "svc-nginx",
        "proxy_password": "proxy-secret-pw",
    }

    # Seed Output Profile & Deployment
    out_resp = api_client.post(
        "/api/v1/outputs",
        json={
            "name": "NIM Prod Output",
            "output": {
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
        },
    )
    assert out_resp.status_code == 201
    out_id = out_resp.json()["id"]

    dep_resp = api_client.post(
        "/api/v1/deployments",
        json={
            "name": "Petstore Gateway",
            "use_case": "api_gateway",
            "ui_state": default_apigw_state(),
        },
    )
    assert dep_resp.status_code == 201
    dep_id = dep_resp.json()["id"]

    # Create Saved & Full Composer referencing the license strictly by UUID
    comp_resp = api_client.post(
        "/api/v1/compositions",
        json={
            "name": "Prod Petstore Full Bundle",
            "output_id": out_id,
            "deployment_id": dep_id,
            "license_id": lic_id,
        },
    )
    assert comp_resp.status_code == 201
    comp_id = comp_resp.json()["id"]

    # Full Composer metadata JSON must reference license by UUID ONLY and NEVER contain the actual JWT token
    comp_meta = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert comp_meta["license_id"] == lic_id
    assert "license_name" not in comp_meta
    assert secret_jwt not in json.dumps(comp_meta)

    # Composed full declaration dynamically injects .output.license from Redis
    comp_full = api_client.get(f"/api/v1/compositions/{comp_id}/declaration")
    assert comp_full.status_code == 200
    full_json = comp_full.json()
    ConfigDeclaration.model_validate(full_json)
    assert full_json["output"]["license"] == {
        "endpoint": "nim-licensing.corp.internal:443",
        "token": secret_jwt,
        "ssl_verify": False,
        "grace_period": True,
        "proxy": "proxy.corp.internal:3128",
        "proxy_username": "svc-nginx",
        "proxy_password": "proxy-secret-pw",
    }

    # Query endpoint /api/v1/declarations/full with license_id also injects .output.license
    query_full = api_client.get(
        "/api/v1/declarations/full",
        params={
            "output_id": out_id,
            "deployment_id": dep_id,
            "license_id": lic_id,
        },
    )
    assert query_full.status_code == 200
    assert query_full.json()["output"]["license"]["token"] == secret_jwt

    # Renaming the license and changing its description preserves UUID references without breaking dependencies
    ren_resp = api_client.put(
        f"/api/v1/licenses/{lic_id}",
        json={
            "name": "Enterprise R33 License Renamed",
            "description": "Renamed license description",
            "data": lic_decl.json(),
        },
    )
    assert ren_resp.status_code == 200
    comp_after_rename = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert comp_after_rename["license_id"] == lic_id
    assert "license_name" not in comp_after_rename
    assert secret_jwt not in json.dumps(comp_after_rename)
    assert api_client.get(f"/api/v1/compositions/{comp_id}/declaration").status_code == 200

    # Deleting the license removes it cleanly without valid/invalid state fields on Composer
    del_resp = api_client.delete(f"/api/v1/licenses/{lic_id}")
    assert del_resp.status_code == 200
    comp_after_del = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert "invalid" not in comp_after_del
    assert "invalid_reasons" not in comp_after_del
    assert api_client.get(f"/api/v1/compositions/{comp_id}/declaration").status_code == 422

    # Recreating the missing license with its UUID restores full declaration assembly
    recreate = api_client.post(
        "/api/v1/licenses",
        json={"id": lic_id, "name": "Enterprise R33 License Restored", "data": lic_decl.json()},
    )
    assert recreate.status_code == 201
    comp_healed = api_client.get(f"/api/v1/compositions/{comp_id}").json()
    assert "invalid" not in comp_healed
    assert api_client.get(f"/api/v1/compositions/{comp_id}/declaration").status_code == 200


def test_licenses_strictly_redis_only_and_never_pushed_to_github(fake_store: RedisStore) -> None:
    """Verify NGINX Licenses and JWT tokens are NEVER pushed to GitHub, while Full Composers
    pushed to GitHub store only ``license_name``."""
    gh_server = InMemoryGitHubServer()
    gh_server.create_repo(org="f5-sec", repo="safe-gitops", pat="ghp_safe_token_1234", initial_files=None)
    set_github_http_transport_for_tests(httpx.MockTransport(gh_server.handler))
    try:
        gh_prof = fake_store.save_github_profile(
            name="Safe GitOps Repo",
            organization="f5-sec",
            repository="safe-gitops",
            pat="ghp_safe_token_1234",
            branch="main",
        )

        secret_jwt = build_sample_nginx_license_jwt(
            sub="FNI-SUPER-SECRET-SUBSCRIPTION",
            f5_sat=1893456000,
        )
        saved_lic = fake_store.save_license(
            name="Confidential NGINX License",
            data={
                "endpoint": "product.connect.nginx.com",
                "token": secret_jwt,
                "ssl_verify": True,
                "grace_period": False,
                "proxy": "",
                "proxy_username": "",
                "proxy_password": "",
            },
            description="Must never leave Redis",
        )
        # Creating a license while GitHub is configured must NOT flag git_sync or pending_push
        assert "git_sync" not in saved_lic
        assert fake_store.summary()["counts"]["licenses"] == 1
        assert fake_store.summary()["counts"]["git_updated_total"] == 0
        assert fake_store.summary()["counts"]["git_pending_push_total"] == 0

        cands_only_lic = list_push_candidates_for_github_profile(fake_store, gh_prof["id"])
        assert cands_only_lic["updated"] == []
        assert cands_only_lic["other_local"] == []

        # Create Output, Deployment, and Full Composer referencing 'Confidential NGINX License'
        out = fake_store.save_output(
            name="Prod NIM",
            output_data={
                "type": "nms",
                "synchronous": True,
                "nms": {
                    "url": "https://nim.example.com",
                    "username": "admin",
                    "password": "pw",
                    "instancegroup": "ig1",
                    "synctime": 0,
                },
            },
        )
        agw_decl = build_api_gateway_declaration(default_apigw_state(), fake_store)
        dep = fake_store.save_deployment(
            name="Prod GW",
            use_case="api_gateway",
            declaration=agw_decl,
            ui_state=default_apigw_state(),
        )
        comp = fake_store.save_composition(
            name="Prod Full Composer",
            output_id=out["id"],
            deployment_id=dep["id"],
            license_id=saved_lic["id"],
        )
        assert comp["license_id"] == saved_lic["id"]
        assert "license_name" not in comp
        assert secret_jwt not in json.dumps(comp)

        push_res = push_redis_changes_to_github(fake_store, gh_prof["id"], include_all_local=True)
        assert push_res["pushed_count"] == 3  # output + deployment + composer (NO license!)
        assert not any("license" in p.lower() for p in push_res["files_committed"])

        remote_files = gh_server.get_branch_files("f5-sec", "safe-gitops", "main")
        serialized_repo = json.dumps(remote_files)
        assert secret_jwt not in serialized_repo
        assert "FNI-SUPER-SECRET-SUBSCRIPTION" not in serialized_repo
        assert remote_files["composers/Prod_Full_Composer.json"]["license_id"] == saved_lic["id"]
        assert "license_name" not in remote_files["composers/Prod_Full_Composer.json"]
        assert "full_declaration" not in remote_files["composers/Prod_Full_Composer.json"]

        # Pull into a fresh Redis instance where the license hasn't been added yet
        fresh_store = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
        gh_prof_2 = fresh_store.save_github_profile(
            name="Safe GitOps Reader",
            organization="f5-sec",
            repository="safe-gitops",
            pat="ghp_safe_token_1234",
            branch="main",
        )
        pull_res = pull_github_profile_to_redis(fresh_store, gh_prof_2["id"])
        assert pull_res["total_pulled"] == 3
        assert fresh_store.list_licenses() == []

        pulled_comp = fresh_store.list_compositions()[0]
        assert pulled_comp["license_id"] == saved_lic["id"]
        assert "invalid" not in pulled_comp
        assert pulled_comp["git_sync"]["updated"] is False

        # Once the operator adds the license with its UUID to local Redis, it resolves cleanly
        fresh_store.save_license(
            name="Confidential NGINX License",
            data=saved_lic["data"],
            license_id=saved_lic["id"],
        )
        healed_comp = fresh_store.get_composition(pulled_comp["id"])
        assert healed_comp is not None and "invalid" not in healed_comp
    finally:
        set_github_http_transport_for_tests(None)
