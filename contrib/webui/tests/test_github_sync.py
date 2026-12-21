"""Unit and REST API integration tests for multi-repository GitHub Source-of-Truth synchronization."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient

from app.builder import build_api_gateway_declaration
from app.config import get_settings
from app.github_sync import (
    GitHubSyncError,
    execute_pull_stepwise_async,
    execute_push_stepwise_async,
    generate_github_commit_message,
    list_push_candidates_for_github_profile,
    pull_github_profile_to_redis,
    push_redis_changes_to_github,
    resync_entity_from_github,
    set_github_http_transport_for_tests,
    verify_github_profile_connection,
)
from app.store import RedisStore
from app.ui.apigw_view import default_apigw_state


class InMemoryGitHubServer:
    """In-memory multi-repository GitHub REST API v3 simulator supporting Git Data & Contents endpoints."""

    def __init__(self) -> None:
        self.repos: dict[str, dict[str, Any]] = {}

    def create_repo(
        self,
        org: str,
        repo: str,
        pat: str,
        default_branch: str = "main",
        initial_files: dict[str, Any] | None = None,
    ) -> None:
        key = f"{org}/{repo}"
        blobs: dict[str, str] = {}
        trees: dict[str, dict[str, str]] = {}
        commits: dict[str, dict[str, Any]] = {}
        branches: dict[str, str] = {}

        if initial_files:
            tree_map: dict[str, str] = {}
            for path, content_obj in initial_files.items():
                text = content_obj if isinstance(content_obj, str) else (json.dumps(content_obj, indent=2) + "\n")
                b_sha = hashlib.sha1(f"blob:{path}:{text}".encode("utf-8")).hexdigest()
                blobs[b_sha] = text
                tree_map[path] = b_sha
            t_sha = hashlib.sha1(f"tree:{sorted(tree_map.items())}".encode("utf-8")).hexdigest()
            trees[t_sha] = tree_map
            c_sha = hashlib.sha1(f"commit:init:{t_sha}".encode("utf-8")).hexdigest()
            commits[c_sha] = {"sha": c_sha, "tree": t_sha, "message": "Initial seed commit", "parents": []}
            branches[default_branch] = c_sha

        self.repos[key] = {
            "org": org,
            "repo": repo,
            "pat": pat,
            "default_branch": default_branch,
            "blobs": blobs,
            "trees": trees,
            "commits": commits,
            "branches": branches,
            "metadata_only_pat": False,
            "disable_git_ref_get": False,
        }

    def get_branch_files(self, org: str, repo: str, branch: str = "main") -> dict[str, Any]:
        r = self.repos[f"{org}/{repo}"]
        c_sha = r["branches"].get(branch, "")
        if not c_sha:
            return {}
        t_sha = r["commits"][c_sha]["tree"]
        return {
            path: (json.loads(r["blobs"][b_sha]) if path.lower().endswith(".json") else r["blobs"][b_sha])
            for path, b_sha in r["trees"][t_sha].items()
        }

    def get_commit_history(self, org: str, repo: str, branch: str = "main") -> list[dict[str, Any]]:
        r = self.repos[f"{org}/{repo}"]
        history: list[dict[str, Any]] = []
        cur = r["branches"].get(branch, "")
        while cur and cur in r["commits"]:
            c = r["commits"][cur]
            history.append(c)
            cur = c["parents"][0] if c["parents"] else ""
        return history

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = [p for p in request.url.path.split("/") if p]
        if len(parts) < 3 or parts[0] != "repos":
            return httpx.Response(404, json={"message": "Not Found"})
        org, repo = parts[1], parts[2]
        key = f"{org}/{repo}"
        if key not in self.repos:
            return httpx.Response(404, json={"message": f"Repository {key} not found"})

        r = self.repos[key]
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr != f"Bearer {r['pat']}":
            return httpx.Response(401, json={"message": "Bad credentials"})

        rest = parts[3:]
        method = request.method.upper()

        # GET /repos/{org}/{repo}
        if not rest and method == "GET":
            return httpx.Response(
                200,
                json={
                    "full_name": key,
                    "default_branch": r["default_branch"],
                    "private": True,
                    "size": 12 if r["commits"] else 0,
                    "html_url": f"https://github.com/{key}",
                    "permissions": {"pull": True, "push": not r["metadata_only_pat"], "admin": False},
                },
            )

        # Simulate Fine-grained PAT with Metadata: Read-only and NO Contents permission
        if r.get("metadata_only_pat"):
            if rest and rest[0] == "branches":
                return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
            return httpx.Response(404, json={"message": "Not Found"})

        # GET /repos/{org}/{repo}/branches or GET /repos/{org}/{repo}/branches/{branch...}
        if len(rest) >= 1 and rest[0] == "branches" and method == "GET":
            if len(rest) == 1:
                return httpx.Response(
                    200,
                    json=[
                        {"name": br_name, "commit": {"sha": c_sha}}
                        for br_name, c_sha in sorted(r["branches"].items())
                    ],
                )
            branch = "/".join(rest[1:])
            c_sha = r["branches"].get(branch)
            if not c_sha:
                return httpx.Response(404, json={"message": "Branch not found"})
            t_sha = r["commits"][c_sha]["tree"]
            return httpx.Response(
                200,
                json={
                    "name": branch,
                    "commit": {
                        "sha": c_sha,
                        "commit": {"tree": {"sha": t_sha}},
                    },
                },
            )

        # GET ONLY: /repos/{org}/{repo}/git/ref/heads/{branch...} (real GitHub returns 404 for PATCH on singular /git/ref/)
        if len(rest) >= 4 and rest[0] == "git" and rest[1] == "ref" and rest[2] == "heads":
            if method != "GET" or r.get("disable_git_ref_get"):
                return httpx.Response(404, json={"message": "Not Found"})
            if not r["commits"]:
                return httpx.Response(409, json={"message": "Git Repository is empty."})
            branch = "/".join(rest[3:])
            sha = r["branches"].get(branch)
            if not sha:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": f"refs/heads/{branch}", "object": {"sha": sha}})

        # PATCH ONLY: /repos/{org}/{repo}/git/refs/heads/{branch...} (real GitHub plural /git/refs/ endpoint)
        if len(rest) >= 4 and rest[0] == "git" and rest[1] == "refs" and rest[2] == "heads":
            branch = "/".join(rest[3:])
            if method == "PATCH":
                if branch not in r["branches"]:
                    return httpx.Response(422, json={"message": "Reference does not exist"})
                body = json.loads(request.content.decode("utf-8"))
                r["branches"][branch] = body["sha"]
                return httpx.Response(200, json={"ref": f"refs/heads/{branch}", "object": {"sha": body["sha"]}})

        # POST /repos/{org}/{repo}/git/refs
        if rest == ["git", "refs"] and method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            ref_name = str(body["ref"]).removeprefix("refs/heads/")
            r["branches"][ref_name] = body["sha"]
            return httpx.Response(201, json={"ref": body["ref"], "object": {"sha": body["sha"]}})

        # GET /repos/{org}/{repo}/git/commits/{sha} or POST /repos/{org}/{repo}/git/commits
        if len(rest) >= 2 and rest[0] == "git" and rest[1] == "commits":
            if len(rest) == 3 and method == "GET":
                c_sha = rest[2]
                c_obj = r["commits"].get(c_sha)
                if not c_obj:
                    return httpx.Response(404, json={"message": "Commit not found"})
                return httpx.Response(
                    200,
                    json={"sha": c_sha, "tree": {"sha": c_obj["tree"]}, "message": c_obj["message"]},
                )
            if len(rest) == 2 and method == "POST":
                body = json.loads(request.content.decode("utf-8"))
                c_sha = hashlib.sha1(
                    f"commit:{body['tree']}:{body['message']}:{len(r['commits'])}".encode("utf-8")
                ).hexdigest()
                r["commits"][c_sha] = {
                    "sha": c_sha,
                    "tree": body["tree"],
                    "message": body["message"],
                    "parents": list(body.get("parents") or []),
                }
                return httpx.Response(201, json={"sha": c_sha, "message": body["message"]})

        # GET /repos/{org}/{repo}/git/trees/{sha} or POST /repos/{org}/{repo}/git/trees
        if len(rest) >= 2 and rest[0] == "git" and rest[1] == "trees":
            if len(rest) == 3 and method == "GET":
                t_sha = rest[2]
                # Support commit sha passed directly too
                if t_sha in r["commits"]:
                    t_sha = r["commits"][t_sha]["tree"]
                t_map = r["trees"].get(t_sha)
                if t_map is None:
                    return httpx.Response(404, json={"message": "Tree not found"})
                seen_dirs: set[str] = set()
                tree_list: list[dict[str, str]] = []
                for p, b_sha in sorted(t_map.items()):
                    parts_p = p.split("/")
                    for depth in range(1, len(parts_p)):
                        dir_p = "/".join(parts_p[:depth])
                        if dir_p not in seen_dirs:
                            seen_dirs.add(dir_p)
                            dir_sha = hashlib.sha1(f"dir:{dir_p}".encode("utf-8")).hexdigest()
                            tree_list.append({"path": dir_p, "mode": "040000", "type": "tree", "sha": dir_sha})
                    tree_list.append({"path": p, "mode": "100644", "type": "blob", "sha": b_sha})
                return httpx.Response(200, json={"sha": t_sha, "tree": tree_list, "truncated": False})
            if len(rest) == 2 and method == "POST":
                body = json.loads(request.content.decode("utf-8"))
                base_sha = body.get("base_tree")
                merged = dict(r["trees"].get(base_sha, {})) if base_sha else {}
                for item in body.get("tree") or []:
                    p = item["path"]
                    content_str = item["content"]
                    b_sha = hashlib.sha1(f"blob:{p}:{content_str}:{len(r['blobs'])}".encode("utf-8")).hexdigest()
                    r["blobs"][b_sha] = content_str
                    merged[p] = b_sha
                new_t_sha = hashlib.sha1(
                    f"tree:{sorted(merged.items())}:{len(r['trees'])}".encode("utf-8")
                ).hexdigest()
                r["trees"][new_t_sha] = merged
                return httpx.Response(201, json={"sha": new_t_sha})

        # GET /repos/{org}/{repo}/git/blobs/{sha}
        if len(rest) == 3 and rest[0] == "git" and rest[1] == "blobs" and method == "GET":
            b_sha = rest[2]
            if b_sha not in r["blobs"]:
                return httpx.Response(404, json={"message": "Blob not found"})
            b64 = base64.b64encode(r["blobs"][b_sha].encode("utf-8")).decode("ascii")
            return httpx.Response(200, json={"sha": b_sha, "encoding": "base64", "content": b64})

        # GET or PUT /repos/{org}/{repo}/contents/{path...}
        if len(rest) >= 2 and rest[0] == "contents":
            file_path = "/".join(rest[1:])
            if method == "GET":
                ref = request.url.params.get("ref") or r["default_branch"]
                c_sha = r["branches"].get(ref, "")
                if not c_sha:
                    return httpx.Response(404, json={"message": "Ref not found"})
                t_map = r["trees"][r["commits"][c_sha]["tree"]]
                if file_path not in t_map:
                    return httpx.Response(404, json={"message": "File not found"})
                b_sha = t_map[file_path]
                b64 = base64.b64encode(r["blobs"][b_sha].encode("utf-8")).decode("ascii")
                return httpx.Response(200, json={"path": file_path, "sha": b_sha, "encoding": "base64", "content": b64})
            if method == "PUT":
                body = json.loads(request.content.decode("utf-8"))
                branch = body.get("branch") or r["default_branch"]
                decoded = base64.b64decode(body["content"]).decode("utf-8")
                b_sha = hashlib.sha1(f"blob:{file_path}:{decoded}:{len(r['blobs'])}".encode("utf-8")).hexdigest()
                r["blobs"][b_sha] = decoded
                prev_c = r["branches"].get(branch, "")
                prev_tree = dict(r["trees"][r["commits"][prev_c]["tree"]]) if prev_c else {}
                prev_tree[file_path] = b_sha
                t_sha = hashlib.sha1(f"tree:{sorted(prev_tree.items())}:{len(r['trees'])}".encode("utf-8")).hexdigest()
                r["trees"][t_sha] = prev_tree
                c_sha = hashlib.sha1(f"commit:{t_sha}:{body['message']}".encode("utf-8")).hexdigest()
                r["commits"][c_sha] = {
                    "sha": c_sha,
                    "tree": t_sha,
                    "message": body["message"],
                    "parents": [prev_c] if prev_c else [],
                }
                r["branches"][branch] = c_sha
                return httpx.Response(
                    201,
                    json={"content": {"path": file_path, "sha": b_sha}, "commit": {"sha": c_sha}},
                )

        return httpx.Response(404, json={"message": f"Unhandled mock route {method} {request.url.path}"})


@pytest.fixture()
def mock_github() -> Any:
    server = InMemoryGitHubServer()
    transport = httpx.MockTransport(server.handler)
    set_github_http_transport_for_tests(transport)
    try:
        yield server
    finally:
        set_github_http_transport_for_tests(None)


def _seed_sample_repo_files(temp_store: RedisStore) -> dict[str, Any]:
    temp_store.save_profile(
        "rate_limit",
        "rl_git_100",
        {"name": "rl_git_100", "key": "$binary_remote_addr", "size": "10m", "rate": "100r/s"},
    )
    agw_state = default_apigw_state()
    agw_state["rate_limit_rules"] = [
        {"profile": "rl_git_100", "httpcode": 429, "burst": 10, "delay": 0, "enforce_on_paths": False, "paths": []}
    ]
    compiled_agw = build_api_gateway_declaration(agw_state, temp_store)
    return {
        "outputs/nim_git_out.json": {
            "kind": "output_profile",
            "id": "out-git-1",
            "name": "NIM Git Output",
            "description": "From GitHub",
            "output": {"type": "nms", "synchronous": True, "nms": {"url": "https://nim.git.example.com", "instancegroup": "ig-git"}},
        },
        "profiles/rate_limit/rl_git_100.json": {
            "kind": "profile",
            "id": "prof-rl-1",
            "category": "rate_limit",
            "subtype": "http_rate_limit",
            "name": "rl_git_100",
            "description": "Initial Git rate limit",
            "data": {"name": "rl_git_100", "key": "$binary_remote_addr", "size": "10m", "rate": "100r/s"},
        },
        "deployments/api_gateway/Petstore_Git_GW.json": {
            "kind": "deployment",
            "id": "dep-git-1",
            "name": "Petstore Git GW",
            "description": "Git-managed API Gateway",
            "use_case": "api_gateway",
            "declaration": compiled_agw,
            "ui_state": agw_state,
        },
        "composers/Prod_Git_Full.json": {
            "kind": "full_composer",
            "id": "comp-git-1",
            "name": "Prod Git Full",
            "description": "Full GitOps bundle",
            "output_id": "out-git-1",
            "output_name": "NIM Git Output",
            "deployment_id": "dep-git-1",
            "deployment_name": "Petstore Git GW",
        },
    }


def test_github_pull_local_edit_flagging_resync_and_multi_repo_push(
    fake_store: RedisStore,
    mock_github: InMemoryGitHubServer,
) -> None:
    scratch_store = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    mock_github.create_repo(
        org="acme-staging",
        repo="nginx-configs",
        pat="ghp_staging_secret_1234",
        initial_files=_seed_sample_repo_files(scratch_store),
    )
    # Second completely empty repository in a different org to test multi-repo promotion & initialization
    mock_github.create_repo(
        org="acme-prod",
        repo="nginx-prod-configs",
        pat="ghp_prod_secret_5678",
        initial_files=None,
    )

    gh_stg = fake_store.save_github_profile(
        name="Staging GitHub",
        organization="acme-staging",
        repository="nginx-configs",
        pat="ghp_staging_secret_1234",
        branch="main",
        enabled=True,
    )
    gh_prod = fake_store.save_github_profile(
        name="Prod GitHub",
        organization="acme-prod",
        repository="nginx-prod-configs",
        pat="ghp_prod_secret_5678",
        branch="main",
        enabled=True,
    )

    # 1. Pull from Staging GitHub into Redis
    pull_res = pull_github_profile_to_redis(fake_store, gh_stg["id"])
    assert pull_res["total_pulled"] == 4
    assert fake_store.summary()["counts"]["git_updated_total"] == 0

    out_rec = fake_store.get_output("out-git-1")
    rl_rec = fake_store.get_profile("rate_limit", "prof-rl-1")
    dep_rec = fake_store.get_deployment("dep-git-1")
    comp_rec = fake_store.get_composition("comp-git-1")
    assert out_rec and out_rec["git_sync"]["updated"] is False
    assert rl_rec and rl_rec["git_sync"]["updated"] is False
    assert dep_rec and dep_rec["git_sync"]["updated"] is False
    assert comp_rec and comp_rec["git_sync"]["updated"] is False

    # 2. Modify the pulled profile (including renaming rl_git_100 -> rl_git_mistake) and output profile in Redis
    fake_store.save_output(
        name="NIM Git Output Edited",
        output_data=out_rec["output"],
        description="Changed locally",
        output_id=out_rec["id"],
    )
    fake_store.save_profile(
        category="rate_limit",
        name="rl_git_mistake",
        data={"name": "rl_git_mistake", "key": "$binary_remote_addr", "size": "20m", "rate": "999r/s"},
        subtype="http_rate_limit",
        profile_id=rl_rec["id"],
    )

    counts = fake_store.summary()["counts"]
    assert counts["outputs_updated"] == 1
    assert counts["profiles_updated_by_category"]["rate_limit"] == 1
    # Because Petstore Git GW references rl_rec by UUID, renaming rl_git_100 -> rl_git_mistake
    # does NOT break or dirty Petstore Git GW in git_sync while compiling the updated name cleanly!
    assert counts["deployments_api_gateway_updated"] == 0
    dep_after_rl_edit = fake_store.get_deployment("dep-git-1")
    assert dep_after_rl_edit is not None
    assert dep_after_rl_edit["ui_state"]["rate_limit_rules"][0]["profile"] == rl_rec["id"]
    assert dep_after_rl_edit["declaration"]["http"]["rate_limit"][0]["name"] == "rl_git_mistake"

    # 3. Resync rl_git_mistake from GitHub -> restores rl_git_100 AND cascades revert back to Petstore Git GW!
    resynced_rl = resync_entity_from_github(fake_store, "profile", rl_rec["id"], category="rate_limit")
    assert resynced_rl["name"] == "rl_git_100"
    assert resynced_rl["data"]["rate"] == "100r/s"
    assert resynced_rl["git_sync"]["updated"] is False
    counts_after_resync = fake_store.summary()["counts"]
    assert counts_after_resync["profiles_updated_by_category"]["rate_limit"] == 0
    assert counts_after_resync["deployments_api_gateway_updated"] == 0
    assert counts_after_resync["outputs_updated"] == 1

    # 4. Modify rate_limit rate cleanly (without rename) + composer description, then Commit & Push back to Staging
    fake_store.save_profile(
        category="rate_limit",
        name="rl_git_100",
        data={"name": "rl_git_100", "key": "$binary_remote_addr", "size": "10m", "rate": "250r/s"},
        subtype="http_rate_limit",
        description="Initial Git rate limit",
        profile_id=rl_rec["id"],
    )
    fake_store.save_composition(
        name="Prod Git Full",
        output_id="out-git-1",
        deployment_id="dep-git-1",
        description="Updated composer notes",
        composition_id="comp-git-1",
    )
    assert fake_store.summary()["counts"]["git_updated_total"] == 3

    push_stg = push_redis_changes_to_github(fake_store, gh_stg["id"])
    assert push_stg["pushed_count"] == 3
    assert "- Output Profiles: NIM Git Output Edited" in push_stg["commit_message"]
    assert "- Profiles: rate_limit/rl_git_100" in push_stg["commit_message"]
    assert "- Full Composers: Prod Git Full" in push_stg["commit_message"]
    assert fake_store.summary()["counts"]["git_updated_total"] == 0

    # Verify remote Staging repo has the new commit and updated JSON contents
    stg_files = mock_github.get_branch_files("acme-staging", "nginx-configs", "main")
    assert stg_files["profiles/rate_limit/rl_git_100.json"]["data"]["rate"] == "250r/s"

    # 5. Multi-repo promotion: push all local Redis objects to empty Prod GitHub repo, then pull into fresh Redis
    push_prod = push_redis_changes_to_github(fake_store, gh_prod["id"], include_all_local=True)
    assert push_prod["pushed_count"] == 4
    assert "- Output Profiles:" in push_prod["commit_message"]
    assert "- Profiles:" in push_prod["commit_message"]
    assert "- Deployments:" in push_prod["commit_message"]
    assert "- Full Composers:" in push_prod["commit_message"]

    fresh_redis = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    prod_prof_2 = fresh_redis.save_github_profile(
        name="Prod Reader",
        organization="acme-prod",
        repository="nginx-prod-configs",
        pat="ghp_prod_secret_5678",
    )
    pull_prod = pull_github_profile_to_redis(fresh_redis, prod_prof_2["id"])
    assert pull_prod["total_pulled"] == 4
    assert fresh_redis.find_profile_by_name("rate_limit", "rl_git_100")["data"]["rate"] == "250r/s"


def test_github_rest_api_endpoints(
    api_client: TestClient,
    mock_github: InMemoryGitHubServer,
) -> None:
    scratch_store = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    mock_github.create_repo(
        org="f5-gitops",
        repo="dapi-repo",
        pat="ghp_rest_api_token_9999",
        initial_files=_seed_sample_repo_files(scratch_store),
    )

    # Missing PAT when enabled -> 422
    bad_create = api_client.post(
        "/api/v1/github/profiles",
        json={"name": "Missing PAT", "enabled": True, "organization": "f5-gitops", "repository": "dapi-repo", "pat": ""},
    )
    assert bad_create.status_code == 422

    created = api_client.post(
        "/api/v1/github/profiles",
        json={
            "name": "GitOps Main",
            "enabled": True,
            "organization": "f5-gitops",
            "repository": "dapi-repo",
            "pat": "ghp_rest_api_token_9999",
            "branch": "main",
        },
    )
    assert created.status_code == 201
    gh_body = created.json()
    gh_id = gh_body["id"]
    # PAT is masked on API responses
    assert "••••" in gh_body["pat"]
    assert "9999" in gh_body["pat"]

    assert api_client.post(f"/api/v1/github/profiles/{gh_id}/verify").status_code == 200
    pull_r = api_client.post(f"/api/v1/github/profiles/{gh_id}/pull")
    assert pull_r.status_code == 200
    assert pull_r.json()["total_pulled"] == 4

    # Edit rate_limit profile via REST -> shows up in /changes with auto-generated commit message
    upd_r = api_client.put(
        "/api/v1/profiles/rate_limit/prof-rl-1",
        json={"data": {"name": "rl_git_100", "key": "$binary_remote_addr", "size": "10m", "rate": "500r/s"}},
    )
    assert upd_r.status_code == 200

    changes_r = api_client.get(f"/api/v1/github/profiles/{gh_id}/changes")
    assert changes_r.status_code == 200
    ch_json = changes_r.json()
    assert len(ch_json["updated"]) == 1
    assert "- Profiles: rate_limit/rl_git_100" in ch_json["commit_message"]

    # Resync via /api/v1/github/resync -> reverts rate back to 100r/s
    resync_r = api_client.post(
        "/api/v1/github/resync",
        json={"entity_type": "profile", "category": "rate_limit", "id": "prof-rl-1"},
    )
    assert resync_r.status_code == 200
    assert resync_r.json()["data"]["rate"] == "100r/s"
    assert len(api_client.get(f"/api/v1/github/profiles/{gh_id}/changes").json()["updated"]) == 0


def test_github_subdirectory_created_on_first_push_and_branch_main_resolution(
    fake_store: RedisStore,
    mock_github: InMemoryGitHubServer,
) -> None:
    """Verify:
    1. Configuring a repository subdirectory that does not yet exist creates it automatically during the first push
       (both when pushing 0 entries to initialize and when pushing local Redis entries), preserving existing repo files.
    2. Branch 'main' works via both /git/ref/heads/main and fallback /branches/main, normalizes 'refs/heads/main',
       uses plural PATCH /git/refs/heads/main, and clearly diagnoses metadata-only PATs lacking 'Contents' permission.
    """
    mock_github.create_repo(
        org="acme-monorepo",
        repo="platform-gitops",
        pat="ghp_monorepo_token_7777",
        default_branch="main",
        initial_files={"README.md": "# Platform GitOps Monorepo\n"},
    )
    # Force fallback through GET /repos/{org}/{repo}/branches/main to verify resilience
    mock_github.repos["acme-monorepo/platform-gitops"]["disable_git_ref_get"] = True

    fake_store.save_output(
        name="Edge NIM Out",
        output_data={"type": "nms", "synchronous": True, "nms": {"url": "https://nim.edge.internal", "instancegroup": "edge-ig"}},
    )
    fake_store.save_profile(
        category="rate_limit",
        name="rl_subdir_50",
        data={"name": "rl_subdir_50", "key": "$binary_remote_addr", "size": "10m", "rate": "50r/s"},
    )

    # Profile A: Subdirectory 'clusters/eu-west/dapi' does NOT exist yet on 'main'; push with 0 selected entries initializes it
    gh_eu = fake_store.save_github_profile(
        name="EU West Subdir",
        organization="https://github.com/acme-monorepo",
        repository="https://github.com/acme-monorepo/platform-gitops.git",
        pat="ghp_monorepo_token_7777",
        branch="refs/heads/main",
        base_path="/clusters/eu-west/dapi/",
        enabled=True,
    )
    assert gh_eu["organization"] == "acme-monorepo"
    assert gh_eu["repository"] == "platform-gitops"
    assert gh_eu["branch"] == "main"
    assert gh_eu["base_path"] == "clusters/eu-west/dapi"

    ver_before = verify_github_profile_connection(fake_store, gh_eu["id"])
    assert ver_before["branch"] == "main"
    assert ver_before["branch_exists"] is True
    assert ver_before["subdirectory_exists"] is False

    pull_before = pull_github_profile_to_redis(fake_store, gh_eu["id"])
    assert pull_before["total_pulled"] == 0
    assert pull_before["subdirectory_exists"] is False

    first_init_push = push_redis_changes_to_github(fake_store, gh_eu["id"], selected_keys=[])
    assert first_init_push["branch"] == "main"
    assert first_init_push["subdirectory_created"] == "clusters/eu-west/dapi"
    branch_files_after_init = mock_github.get_branch_files("acme-monorepo", "platform-gitops", "main")
    assert "README.md" in branch_files_after_init
    assert "clusters/eu-west/dapi/.gitkeep" in branch_files_after_init
    assert verify_github_profile_connection(fake_store, gh_eu["id"])["subdirectory_exists"] is True

    # Profile B: Subdirectory 'clusters/us-east/dapi' does NOT exist yet; first push with local Redis entries creates it + writes JSONs
    mock_github.repos["acme-monorepo/platform-gitops"]["disable_git_ref_get"] = False
    gh_us = fake_store.save_github_profile(
        name="US East Subdir",
        organization="acme-monorepo",
        repository="platform-gitops",
        pat="ghp_monorepo_token_7777",
        branch="main",
        base_path="clusters/us-east/dapi",
        enabled=True,
    )
    first_us_push = push_redis_changes_to_github(fake_store, gh_us["id"], include_all_local=True)
    assert first_us_push["subdirectory_created"] == "clusters/us-east/dapi"
    assert first_us_push["pushed_count"] == 2

    branch_files = mock_github.get_branch_files("acme-monorepo", "platform-gitops", "main")
    assert "README.md" in branch_files
    assert "clusters/us-east/dapi/.gitkeep" in branch_files
    assert "clusters/us-east/dapi/outputs/Edge_NIM_Out.json" in branch_files
    assert "clusters/us-east/dapi/profiles/rate_limit/rl_subdir_50.json" in branch_files

    # Second push to 'clusters/us-east/dapi' sees the subdirectory already exists (subdirectory_created == "")
    rl_saved = fake_store.find_profile_by_name("rate_limit", "rl_subdir_50")
    assert rl_saved is not None
    fake_store.save_profile(
        category="rate_limit",
        name="rl_subdir_50",
        data={"name": "rl_subdir_50", "key": "$binary_remote_addr", "size": "10m", "rate": "75r/s"},
        profile_id=rl_saved["id"],
    )
    second_us_push = push_redis_changes_to_github(fake_store, gh_us["id"])
    assert second_us_push["subdirectory_created"] == ""
    assert second_us_push["pushed_count"] == 1
    assert (
        mock_github.get_branch_files("acme-monorepo", "platform-gitops", "main")[
            "clusters/us-east/dapi/profiles/rate_limit/rl_subdir_50.json"
        ]["data"]["rate"]
        == "75r/s"
    )

    # Pull from 'clusters/us-east/dapi' into a brand-new Redis instance imports only that subdirectory's objects
    reader_store = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    gh_us_reader = reader_store.save_github_profile(
        name="US East Reader",
        organization="acme-monorepo",
        repository="platform-gitops",
        pat="ghp_monorepo_token_7777",
        branch="main",
        base_path="clusters/us-east/dapi",
        enabled=True,
    )
    pulled_us = pull_github_profile_to_redis(reader_store, gh_us_reader["id"])
    assert pulled_us["total_pulled"] == 2
    assert reader_store.find_profile_by_name("rate_limit", "rl_subdir_50")["data"]["rate"] == "75r/s"

    # Metadata-only Fine-grained PAT (missing 'Contents' permission) gives an explicit PAT permissions error
    mock_github.repos["acme-monorepo/platform-gitops"]["metadata_only_pat"] = True
    with pytest.raises(ValueError, match="Contents: Read and write"):
        verify_github_profile_connection(fake_store, gh_us["id"])


@pytest.mark.asyncio
async def test_new_entities_flagged_pending_push_and_stepwise_push_with_evidence(
    fake_store: RedisStore,
    mock_github: InMemoryGitHubServer,
) -> None:
    """Verify:
    1. When at least one GitHub profile is configured, newly created Output Profiles, Profiles,
       Deployments, and Full Composers are automatically flagged as needing to be pushed to Git.
    2. execute_push_stepwise_async emits Connecting -> Authentication -> Committing -> Pushing stages
       and captures structured stage + HTTP diagnostic evidence on failures.
    """
    mock_github.create_repo(
        org="acme-gitops",
        repo="edge-bundle",
        pat="ghp_valid_bundle_pat_8888",
        default_branch="main",
        initial_files={"README.md": "# Edge Bundle\n"},
    )
    gh_prof = fake_store.save_github_profile(
        name="Edge Bundle GitHub",
        organization="acme-gitops",
        repository="edge-bundle",
        pat="ghp_valid_bundle_pat_8888",
        branch="main",
        enabled=True,
    )

    # Create all 4 entity kinds AFTER GitHub profile is configured -> all 4 flagged pending_push=True
    new_out = fake_store.save_output(
        name="New Local NIM",
        output_data={"type": "nms", "synchronous": True, "nms": {"url": "https://nim.new.local", "instancegroup": "ig-new"}},
    )
    new_prof = fake_store.save_profile(
        category="resolvers",
        name="new_dns_resolver",
        data={"name": "new_dns_resolver", "address": "10.0.0.53"},
    )
    agw_state = default_apigw_state()
    new_dep = fake_store.save_deployment(
        name="New Local APIGW",
        use_case="api_gateway",
        declaration=build_api_gateway_declaration(agw_state, fake_store),
        ui_state=agw_state,
    )
    new_comp = fake_store.save_composition(
        name="New Local Composer",
        output_id=new_out["id"],
        deployment_id=new_dep["id"],
    )

    for rec in (new_out, new_prof, new_dep, new_comp):
        assert rec["git_sync"]["updated"] is True
        assert rec["git_sync"]["pending_push"] is True

    counts = fake_store.summary()["counts"]
    assert counts["git_pending_push_total"] == 4
    assert counts["git_modified_pulled_total"] == 0
    assert counts["git_updated_total"] == 4

    cands = list_push_candidates_for_github_profile(fake_store, gh_prof["id"])
    assert len(cands["updated"]) == 4

    # Stepwise push success: verify all 4 stages emit running -> done
    seen_stages: list[tuple[str, str]] = []
    seen_logs: list[str] = []
    res = await execute_push_stepwise_async(
        fake_store,
        gh_prof["id"],
        on_stage=lambda stg, status, _det: seen_stages.append((stg, status)),
        on_log=lambda line: seen_logs.append(line),
    )
    assert res["pushed_count"] == 4
    assert seen_stages == [
        ("connecting", "running"),
        ("connecting", "done"),
        ("authentication", "running"),
        ("authentication", "done"),
        ("committing", "running"),
        ("committing", "done"),
        ("pushing", "running"),
        ("pushing", "done"),
    ]
    assert any("[CONNECT]" in ln for ln in seen_logs)
    assert any("[AUTH]" in ln for ln in seen_logs)
    assert any("[COMMIT]" in ln for ln in seen_logs)
    assert any("[PUSH]" in ln for ln in seen_logs)
    assert fake_store.summary()["counts"]["git_updated_total"] == 0
    assert "pending_push" not in fake_store.get_output(new_out["id"])["git_sync"]

    # Stepwise push failure with invalid PAT -> stage='authentication' + HTTP 401 evidence
    bad_gh = fake_store.save_github_profile(
        name="Bad PAT Repo",
        organization="acme-gitops",
        repository="edge-bundle",
        pat="ghp_wrong_secret_0000",
        branch="main",
        base_path="broken-sub",
        enabled=True,
    )
    err_stages: list[tuple[str, str]] = []
    err_logs: list[str] = []
    with pytest.raises(GitHubSyncError) as exc_info:
        await execute_push_stepwise_async(
            fake_store,
            bad_gh["id"],
            selected_keys=[],
            on_stage=lambda stg, status, _det: err_stages.append((stg, status)),
            on_log=lambda line: err_logs.append(line),
        )
    assert exc_info.value.stage == "authentication"
    assert exc_info.value.status_code == 401
    assert "Bad credentials" in exc_info.value.format_evidence()
    assert ("connecting", "done") in err_stages
    assert ("authentication", "error") in err_stages
    assert any("[EVIDENCE]" in ln for ln in err_logs)

    # Stepwise pull success: verify Connecting -> Authentication -> Fetching -> Importing stages + logs
    pull_reader = RedisStore(settings=get_settings(), client=fakeredis.FakeRedis(decode_responses=True))
    gh_pull_ok = pull_reader.save_github_profile(
        name="Edge Bundle Reader",
        organization="acme-gitops",
        repository="edge-bundle",
        pat="ghp_valid_bundle_pat_8888",
        branch="main",
        enabled=True,
    )
    pull_stages: list[tuple[str, str]] = []
    pull_logs: list[str] = []
    pull_res = await execute_pull_stepwise_async(
        pull_reader,
        gh_pull_ok["id"],
        on_stage=lambda stg, status, _det: pull_stages.append((stg, status)),
        on_log=lambda line: pull_logs.append(line),
    )
    assert pull_res["total_pulled"] == 4
    assert pull_stages == [
        ("connecting", "running"),
        ("connecting", "done"),
        ("authentication", "running"),
        ("authentication", "done"),
        ("fetching", "running"),
        ("fetching", "done"),
        ("importing", "running"),
        ("importing", "done"),
    ]
    assert any("[FETCH]" in ln for ln in pull_logs)
    assert any("[IMPORT]" in ln for ln in pull_logs)

    # Stepwise pull failure with invalid PAT -> stage='authentication' + HTTP 401 evidence
    pull_err_stages: list[tuple[str, str]] = []
    pull_err_logs: list[str] = []
    with pytest.raises(GitHubSyncError) as pull_exc_info:
        await execute_pull_stepwise_async(
            fake_store,
            bad_gh["id"],
            on_stage=lambda stg, status, _det: pull_err_stages.append((stg, status)),
            on_log=lambda line: pull_err_logs.append(line),
        )
    assert pull_exc_info.value.stage == "authentication"
    assert pull_exc_info.value.status_code == 401
    assert ("connecting", "done") in pull_err_stages
    assert ("authentication", "error") in pull_err_stages
    assert any("[EVIDENCE]" in ln for ln in pull_err_logs)
