"""GitHub Source-of-Truth synchronization engine (Pull -> Redis, Resync, Commit & Push -> GitHub)."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import httpx

from app.builder import (
    build_and_validate_output,
    compose_full_declaration,
    resolve_deployment_declaration,
    validate_reusable_profile,
)
from app.schemas_v57 import Declaration
from app.store import (
    DEPLOYMENT_USE_CASES,
    PROFILE_CATEGORIES,
    RedisStore,
    build_entity_git_baseline,
    is_masked_token,
    utc_now_iso,
)

_TEST_HTTP_TRANSPORT: httpx.BaseTransport | None = None


def set_github_http_transport_for_tests(transport: httpx.BaseTransport | None) -> None:
    """Inject an in-memory ``httpx.BaseTransport`` (e.g. ``httpx.MockTransport``) for offline test suites."""
    global _TEST_HTTP_TRANSPORT
    _TEST_HTTP_TRANSPORT = transport


def slugify_git_filename(name: str) -> str:
    """Convert an entity display name into a clean, portable JSON filename stem."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("._-")
    return cleaned or "item"


def normalize_git_branch(branch: str) -> str:
    """Normalize a Git branch name (stripping accidental ``refs/heads/``, ``heads/``, or slashes)."""
    b = (branch or "").strip().strip("/")
    if b.startswith("refs/heads/"):
        b = b[len("refs/heads/") :]
    elif b.startswith("heads/"):
        b = b[len("heads/") :]
    return b


def normalize_base_path(base_path: str) -> str:
    """Normalize an optional repository subdirectory path (``''`` for repository root)."""
    return "/".join(seg for seg in (base_path or "").strip().replace("\\", "/").split("/") if seg)


def _join_repo_path(base_path: str, rel_path: str) -> str:
    prefix = normalize_base_path(base_path)
    tail = "/".join(seg for seg in (rel_path or "").strip().replace("\\", "/").split("/") if seg)
    return f"{prefix}/{tail}" if prefix else tail


def _strip_base_path(full_path: str, base_path: str) -> str | None:
    norm_full = "/".join(seg for seg in (full_path or "").strip().replace("\\", "/").split("/") if seg)
    prefix = normalize_base_path(base_path)
    if not prefix:
        return norm_full
    if norm_full == prefix:
        return ""
    if norm_full.startswith(f"{prefix}/"):
        return norm_full[len(prefix) + 1 :]
    return None


def canonical_repo_path_for_entity(
    entity_type: str,
    rec: dict[str, Any],
    base_path: str = "",
) -> str:
    """Return the repository JSON path for *rec* under *base_path*."""
    slug = slugify_git_filename(str(rec.get("name") or rec.get("id") or "item"))
    if entity_type == "output":
        rel = f"outputs/{slug}.json"
    elif entity_type == "profile":
        cat = str(rec.get("category") or "authentication")
        sub = str(rec.get("subtype") or "").strip().lower()
        # Disambiguate subtypes that can share categories (e.g. cert vs key, client vs server, policy vs log_profile)
        if sub and cat in ("authentication", "waf", "certificates", "logging"):
            rel = f"profiles/{cat}/{sub}__{slug}.json"
        else:
            rel = f"profiles/{cat}/{slug}.json"
    elif entity_type == "deployment":
        uc = str(rec.get("use_case") or "reverse_proxy")
        rel = f"deployments/{uc}/{slug}.json"
    else:
        rel = f"composers/{slug}.json"
    return _join_repo_path(base_path, rel)


def serialize_entity_for_github(
    entity_type: str,
    rec: dict[str, Any],
    store: RedisStore,
) -> dict[str, Any]:
    """Serialize a Redis entity record into a deterministic, human-readable GitHub JSON document."""
    if entity_type == "output":
        out_clean = copy.deepcopy(rec["output"])
        # NGINX licenses strictly reside in Redis and are never serialized to GitHub
        out_clean.pop("license", None)
        return {
            "kind": "output_profile",
            "api_version": "v5.7",
            "id": rec["id"],
            "name": rec["name"],
            "description": rec.get("description", ""),
            "output": out_clean,
            "ui_meta": rec.get("ui_meta") or {},
        }
    if entity_type == "profile":
        return {
            "kind": "profile",
            "api_version": "v5.7",
            "id": rec["id"],
            "category": rec["category"],
            "subtype": rec.get("subtype", ""),
            "name": rec["name"],
            "description": rec.get("description", ""),
            "data": rec["data"],
            "ui_meta": rec.get("ui_meta") or {},
        }
    if entity_type == "deployment":
        clean_ui = {
            k: v
            for k, v in copy.deepcopy(rec.get("ui_state") or {}).items()
            if k not in ("deployment_id", "deployment_name", "deployment_description")
        }
        return {
            "kind": "deployment",
            "api_version": "v5.7",
            "id": rec["id"],
            "name": rec["name"],
            "description": rec.get("description", ""),
            "use_case": rec["use_case"],
            "declaration": rec["declaration"],
            "ui_state": clean_ui,
        }

    # composition / full composer (references Output, Deployment, and NGINX License strictly by UUID; never embeds JWT token)
    payload: dict[str, Any] = {
        "kind": "full_composer",
        "api_version": "v5.7",
        "id": rec["id"],
        "name": rec["name"],
        "description": rec.get("description", ""),
        "output_id": str(rec.get("output_id") or ""),
        "deployment_id": str(rec.get("deployment_id") or ""),
        "license_id": str(rec.get("license_id") or ""),
        "dapi_url": rec.get("dapi_url", ""),
        "config_uid": rec.get("config_uid", ""),
    }
    return payload


def generate_github_commit_message(items: list[dict[str, Any]], base_path: str = "") -> str:
    """Automatically generate a structured Git commit message listing all pushed Output Profiles,
    Profiles, Deployments, and Full Composers."""
    outputs: list[str] = []
    profiles: list[str] = []
    deployments: list[str] = []
    composers: list[str] = []

    for it in items:
        etype = str(it.get("entity_type") or "")
        name = str(it.get("name") or it.get("id") or "unnamed")
        if etype == "output":
            outputs.append(name)
        elif etype == "profile":
            cat = str(it.get("category") or "")
            profiles.append(f"{cat}/{name}" if cat else name)
        elif etype == "deployment":
            uc = str(it.get("use_case") or "")
            deployments.append(f"{uc}/{name}" if uc else name)
        elif etype == "composition":
            composers.append(name)

    total = len(outputs) + len(profiles) + len(deployments) + len(composers)
    if total == 0:
        clean_base = normalize_base_path(base_path)
        if clean_base:
            return f"Initialize NGINX Declarative Studio subdirectory '{clean_base}'"
        return "Sync NGINX Declarative Studio configurations"

    if total == 1:
        single_label = (outputs or profiles or deployments or composers)[0]
        subject = f"Sync NGINX Declarative Studio: {single_label}"
    else:
        subject = f"Sync NGINX Declarative Studio ({total} entries)"

    lines = [subject, ""]
    if outputs:
        lines.append(f"- Output Profiles: {', '.join(outputs)}")
    if profiles:
        lines.append(f"- Profiles: {', '.join(profiles)}")
    if deployments:
        lines.append(f"- Deployments: {', '.join(deployments)}")
    if composers:
        lines.append(f"- Full Composers: {', '.join(composers)}")
    return "\n".join(lines)


class GitHubSyncError(ValueError):
    """Structured GitHub synchronization error carrying failing stage, HTTP request/response, and evidence."""

    def __init__(
        self,
        message: str,
        *,
        stage: str = "",
        request_method: str = "",
        request_url: str = "",
        status_code: int | None = None,
        response_body: str = "",
        response_headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.request_method = request_method
        self.request_url = request_url
        self.status_code = status_code
        self.response_body = response_body
        self.response_headers = dict(response_headers or {})

    def format_evidence(self) -> str:
        """Format human-readable diagnostic evidence for display in the Commit & Push modal."""
        lines: list[str] = []
        if self.stage:
            lines.append(f"Stage: {self.stage.upper()}")
        if self.request_method or self.request_url:
            lines.append(f"Request: {self.request_method} {self.request_url}".strip())
        if self.status_code is not None:
            lines.append(f"HTTP Status: {self.status_code}")
        for hk, hv in self.response_headers.items():
            lines.append(f"Header {hk}: {hv}")
        if self.response_body:
            lines.append(f"Response Evidence:\n{self.response_body}")
        if not lines:
            lines.append(str(self))
        return "\n".join(lines)


class GitHubRestClient:
    """Pure-Python GitHub REST API v3 client using ``httpx`` (supports Git Data atomic multi-file commits)."""

    def __init__(
        self,
        organization: str,
        repository: str,
        pat: str,
        api_base_url: str = "https://api.github.com",
        timeout: float = 25.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.organization = organization.strip().strip("/")
        self.repository = repository.strip().strip("/")
        self.pat = pat.strip()
        self.api_base_url = (api_base_url or "https://api.github.com").strip().rstrip("/")
        self.timeout = timeout
        self._transport = transport if transport is not None else _TEST_HTTP_TRANSPORT

    @property
    def repo_prefix(self) -> str:
        return f"/repos/{quote(self.organization, safe='')}/{quote(self.repository, safe='')}"

    def _client(self) -> httpx.Client:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "nginx-declarative-api-webui",
        }
        if self.pat:
            headers["Authorization"] = f"Bearer {self.pat}"
        return httpx.Client(
            base_url=self.api_base_url,
            headers=headers,
            timeout=self.timeout,
            follow_redirects=True,
            transport=self._transport,
        )

    @staticmethod
    def _extract_diag_headers(resp: httpx.Response) -> dict[str, str]:
        interesting = (
            "x-github-request-id",
            "x-accepted-github-permissions",
            "x-oauth-scopes",
            "x-ratelimit-remaining",
        )
        out: dict[str, str] = {}
        for k in interesting:
            val = resp.headers.get(k)
            if val:
                out[k] = val
        return out

    @classmethod
    def _raise_for_github_error(
        cls,
        resp: httpx.Response,
        context: str,
        stage: str = "",
    ) -> None:
        if resp.status_code < 400:
            return
        detail = ""
        raw_body = resp.text[:1200] if resp.text else ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("message") or "")
                raw_body = json.dumps(body, indent=2)[:1200]
        except Exception:
            detail = raw_body[:240]
        msg = f"GitHub API error during {context} (HTTP {resp.status_code})"
        if detail:
            msg = f"{msg}: {detail}"
        if resp.status_code == 401:
            msg = f"{msg} — Verify that your Personal Access Token (PAT) is valid and has not expired."
        elif resp.status_code == 403 and (
            "personal access token" in detail.lower()
            or "resource not accessible" in detail.lower()
            or not detail
        ):
            msg = (
                f"{msg} — Ensure your GitHub PAT grants Repository permissions -> "
                "'Contents: Read and write' (or 'repo' scope for Classic tokens)."
            )
        req_method = resp.request.method if resp.request is not None else ""
        req_url = str(resp.request.url) if resp.request is not None else ""
        raise GitHubSyncError(
            msg,
            stage=stage,
            request_method=req_method,
            request_url=req_url,
            status_code=resp.status_code,
            response_body=raw_body,
            response_headers=cls._extract_diag_headers(resp),
        )

    def _safe_request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        stage: str = "connecting",
        context: str = "",
        **kwargs: Any,
    ) -> httpx.Response:
        full_url = url if url.startswith(("http://", "https://")) else f"{self.api_base_url}{url}"
        try:
            return client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            ctx = context or f"{method} {full_url}"
            raise GitHubSyncError(
                f"Network connection error during {ctx}: {exc}",
                stage=stage,
                request_method=method,
                request_url=full_url,
                status_code=None,
                response_body=f"{type(exc).__name__}: {exc}",
            ) from exc

    def _fetch_repo_metadata(self, client: httpx.Client, stage: str = "connecting") -> dict[str, Any]:
        resp = self._safe_request(
            client,
            "GET",
            self.repo_prefix,
            stage=stage,
            context=f"connecting to {self.organization}/{self.repository}",
        )
        eff_stage = "authentication" if resp.status_code in (401, 403, 404) else stage
        self._raise_for_github_error(resp, f"accessing {self.organization}/{self.repository}", stage=eff_stage)
        data = resp.json()
        return {
            "full_name": data.get("full_name") or f"{self.organization}/{self.repository}",
            "default_branch": normalize_git_branch(str(data.get("default_branch") or "main")) or "main",
            "private": bool(data.get("private", False)),
            "html_url": data.get("html_url") or f"https://github.com/{self.organization}/{self.repository}",
            "permissions": data.get("permissions") or {},
            "size": int(data.get("size") or 0),
        }

    def _resolve_branch_state(
        self,
        client: httpx.Client,
        branch: str,
        repo_info: dict[str, Any],
    ) -> dict[str, Any]:
        """Resolve whether *branch* exists on the repository, its HEAD commit/tree SHAs, or whether the repo is empty."""
        resolved_branch = normalize_git_branch(branch) or str(repo_info.get("default_branch") or "main")
        enc_ref_branch = quote(resolved_branch, safe="/")

        # 1. Primary lookup: GET /repos/{owner}/{repo}/git/ref/heads/{branch}
        ref_resp = client.get(f"{self.repo_prefix}/git/ref/heads/{enc_ref_branch}")
        if ref_resp.status_code == 200:
            ref_body = ref_resp.json()
            if isinstance(ref_body, dict):
                commit_sha = str(((ref_body.get("object") or {}).get("sha")) or "")
                if commit_sha:
                    commit_resp = client.get(f"{self.repo_prefix}/git/commits/{commit_sha}")
                    self._raise_for_github_error(commit_resp, f"reading commit '{commit_sha[:8]}'")
                    tree_sha = str(((commit_resp.json().get("tree") or {}).get("sha")) or "")
                    return {
                        "branch": resolved_branch,
                        "exists": True,
                        "repo_empty": False,
                        "commit_sha": commit_sha,
                        "tree_sha": tree_sha,
                        "existing_branches": [resolved_branch],
                    }
        elif ref_resp.status_code == 409:
            return {
                "branch": resolved_branch,
                "exists": False,
                "repo_empty": True,
                "commit_sha": "",
                "tree_sha": "",
                "existing_branches": [],
            }
        elif ref_resp.status_code != 404:
            self._raise_for_github_error(ref_resp, f"reading branch '{resolved_branch}'")

        # 2. Fallback lookup: GET /repos/{owner}/{repo}/branches/{branch}
        br_resp = client.get(f"{self.repo_prefix}/branches/{enc_ref_branch}")
        if br_resp.status_code == 200:
            br_body = br_resp.json()
            if isinstance(br_body, dict):
                commit_obj = br_body.get("commit") or {}
                commit_sha = str(commit_obj.get("sha") or "")
                tree_sha = str((((commit_obj.get("commit") or {}).get("tree") or {}).get("sha")) or "")
                if commit_sha and not tree_sha:
                    commit_resp = client.get(f"{self.repo_prefix}/git/commits/{commit_sha}")
                    self._raise_for_github_error(commit_resp, f"reading commit '{commit_sha[:8]}'")
                    tree_sha = str(((commit_resp.json().get("tree") or {}).get("sha")) or "")
                if commit_sha:
                    return {
                        "branch": resolved_branch,
                        "exists": True,
                        "repo_empty": False,
                        "commit_sha": commit_sha,
                        "tree_sha": tree_sha,
                        "existing_branches": [resolved_branch],
                    }
        elif br_resp.status_code == 403:
            self._raise_for_github_error(br_resp, f"reading branch '{resolved_branch}'")

        # 3. Disambiguate empty repository vs missing branch vs Fine-grained PAT missing 'Contents' permission
        list_br_resp = self._safe_request(
            client,
            "GET",
            f"{self.repo_prefix}/branches",
            stage="authentication",
            context=f"listing branches on '{self.organization}/{self.repository}'",
            params={"per_page": "100"},
        )
        if list_br_resp.status_code in (403, 404):
            raw_ev = list_br_resp.text[:1200] if list_br_resp.text else ""
            raise GitHubSyncError(
                f"Connected to repository '{self.organization}/{self.repository}', but your Personal Access Token "
                f"cannot access repository branches or contents (HTTP {list_br_resp.status_code}). "
                f"For Fine-grained PATs, grant Repository permissions -> 'Contents: Read and write' "
                f"(for Classic PATs, grant the 'repo' scope).",
                stage="authentication",
                request_method="GET",
                request_url=str(list_br_resp.request.url) if list_br_resp.request else f"{self.api_base_url}{self.repo_prefix}/branches",
                status_code=list_br_resp.status_code,
                response_body=raw_ev,
                response_headers=self._extract_diag_headers(list_br_resp),
            )
        self._raise_for_github_error(
            list_br_resp,
            f"listing branches on '{self.organization}/{self.repository}'",
            stage="authentication",
        )
        branches_json = list_br_resp.json()
        branch_items = branches_json if isinstance(branches_json, list) else []
        if not branch_items:
            return {
                "branch": resolved_branch,
                "exists": False,
                "repo_empty": True,
                "commit_sha": "",
                "tree_sha": "",
                "existing_branches": [],
            }

        existing_names = [str(b.get("name") or "") for b in branch_items if isinstance(b, dict) and b.get("name")]
        matched_item = next(
            (b for b in branch_items if isinstance(b, dict) and str(b.get("name") or "") == resolved_branch),
            None,
        )
        if matched_item:
            commit_sha = str(((matched_item.get("commit") or {}).get("sha")) or "")
            tree_sha = ""
            if commit_sha:
                commit_resp = client.get(f"{self.repo_prefix}/git/commits/{commit_sha}")
                self._raise_for_github_error(commit_resp, f"reading commit '{commit_sha[:8]}'")
                tree_sha = str(((commit_resp.json().get("tree") or {}).get("sha")) or "")
            return {
                "branch": resolved_branch,
                "exists": True,
                "repo_empty": False,
                "commit_sha": commit_sha,
                "tree_sha": tree_sha,
                "existing_branches": existing_names,
            }

        return {
            "branch": resolved_branch,
            "exists": False,
            "repo_empty": False,
            "commit_sha": "",
            "tree_sha": "",
            "existing_branches": existing_names,
        }

    def _inspect_tree_subdirectory(
        self,
        client: httpx.Client,
        tree_or_commit_sha: str,
        base_path: str,
        branch_label: str,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Fetch recursive Git tree for *tree_or_commit_sha* and check whether *base_path* exists as a directory."""
        clean_base = normalize_base_path(base_path)
        if not tree_or_commit_sha:
            return (not bool(clean_base)), []
        tree_resp = client.get(f"{self.repo_prefix}/git/trees/{tree_or_commit_sha}", params={"recursive": "1"})
        if tree_resp.status_code == 409:
            return (not bool(clean_base)), []
        self._raise_for_github_error(tree_resp, f"listing repository tree '{tree_or_commit_sha[:8]}'")
        tree_items = tree_resp.json().get("tree") or []
        if not clean_base:
            return True, tree_items

        subdir_exists = False
        for entry in tree_items:
            p = str(entry.get("path") or "")
            etype = str(entry.get("type") or "")
            if p == clean_base:
                if etype == "blob":
                    raise ValueError(
                        f"Cannot use repository subdirectory '{clean_base}': a file already exists at that path on branch '{branch_label}'."
                    )
                subdir_exists = True
            elif p.startswith(f"{clean_base}/"):
                subdir_exists = True
        return subdir_exists, tree_items

    def stage_verify_branch(
        self,
        repo_info: dict[str, Any],
        branch: str = "",
    ) -> dict[str, Any]:
        """Stage 3 of Verify (Checking Branch): Inspect target branch and HEAD commit on GitHub."""
        try:
            with self._client() as client:
                return self._resolve_branch_state(client, branch, repo_info)
        except GitHubSyncError as exc:
            exc.stage = "checking_branch"
            raise
        except Exception as exc:
            raise GitHubSyncError(str(exc), stage="checking_branch") from exc

    def stage_verify_path(
        self,
        br_state: dict[str, Any],
        base_path: str = "",
    ) -> tuple[bool, int]:
        """Stage 4 of Verify (Checking Subdirectory & Layout): Inspect Git tree and optional subdirectory."""
        clean_base = normalize_base_path(base_path)
        if not br_state.get("exists"):
            return (not bool(clean_base)), 0
        try:
            with self._client() as client:
                subdir_exists, tree_items = self._inspect_tree_subdirectory(
                    client,
                    str(br_state.get("tree_sha") or br_state.get("commit_sha") or ""),
                    clean_base,
                    str(br_state.get("branch") or "main"),
                )
        except GitHubSyncError as exc:
            exc.stage = "checking_path"
            raise
        except Exception as exc:
            raise GitHubSyncError(str(exc), stage="checking_path") from exc

        if clean_base and not subdir_exists:
            return False, 0

        json_count = 0
        for entry in tree_items:
            if entry.get("type") != "blob":
                continue
            full_path = str(entry.get("path") or "")
            if not full_path.lower().endswith(".json"):
                continue
            rel_path = _strip_base_path(full_path, clean_base)
            if not rel_path:
                continue
            top_seg = rel_path.split("/", 1)[0].lower()
            if top_seg in ("outputs", "profiles", "deployments", "composers", "compositions"):
                json_count += 1
        return subdir_exists, json_count

    def verify_repository(self, branch: str = "", base_path: str = "") -> dict[str, Any]:
        """Verify repository reachability, PAT permissions, target branch status, and optional subdirectory state."""
        clean_base = normalize_base_path(base_path)
        with self._client() as client:
            repo_info = self._fetch_repo_metadata(client)
            br_state = self._resolve_branch_state(client, branch, repo_info)
            subdir_exists = not bool(clean_base)
            if br_state["exists"] and clean_base:
                subdir_exists, _ = self._inspect_tree_subdirectory(
                    client,
                    br_state["tree_sha"] or br_state["commit_sha"],
                    clean_base,
                    br_state["branch"],
                )
            return {
                "full_name": repo_info["full_name"],
                "default_branch": repo_info["default_branch"],
                "private": repo_info["private"],
                "html_url": repo_info["html_url"],
                "permissions": repo_info["permissions"],
                "branch": br_state["branch"],
                "branch_exists": br_state["exists"],
                "repo_empty": br_state["repo_empty"],
                "head_sha": br_state["commit_sha"],
                "existing_branches": br_state["existing_branches"],
                "base_path": clean_base,
                "subdirectory_exists": subdir_exists,
            }

    def inspect_and_list_repo_json_files(
        self,
        branch: str = "",
        base_path: str = "",
    ) -> dict[str, Any]:
        """Inspect target branch/subdirectory and return studio JSON files under *base_path*."""
        clean_base = normalize_base_path(base_path)
        with self._client() as client:
            repo_info = self._fetch_repo_metadata(client)
            br_state = self._resolve_branch_state(client, branch, repo_info)
            resolved_branch = br_state["branch"]

            if br_state["repo_empty"]:
                return {
                    "branch": resolved_branch,
                    "head_sha": "",
                    "repo_empty": True,
                    "branch_exists": False,
                    "subdirectory_exists": not bool(clean_base),
                    "files": [],
                }

            if not br_state["exists"]:
                avail = ", ".join(br_state["existing_branches"][:8]) or repo_info["default_branch"]
                raise GitHubSyncError(
                    f"Branch '{resolved_branch}' does not exist on {self.organization}/{self.repository} "
                    f"(available branches: {avail}). Update the Branch field or Commit & Push to create '{resolved_branch}'.",
                    stage="authentication",
                    request_method="GET",
                    request_url=f"{self.api_base_url}{self.repo_prefix}/branches",
                    status_code=404,
                    response_body=json.dumps({"requested_branch": resolved_branch, "available_branches": br_state["existing_branches"]}, indent=2),
                )

            head_sha = br_state["commit_sha"]
            subdir_exists, tree_items = self._inspect_tree_subdirectory(
                client,
                br_state["tree_sha"] or head_sha,
                clean_base,
                resolved_branch,
            )
            if clean_base and not subdir_exists:
                return {
                    "branch": resolved_branch,
                    "head_sha": head_sha,
                    "repo_empty": False,
                    "branch_exists": True,
                    "subdirectory_exists": False,
                    "files": [],
                }

            matched_files: list[dict[str, Any]] = []
            for entry in tree_items:
                if entry.get("type") != "blob":
                    continue
                full_path = str(entry.get("path") or "")
                if not full_path.lower().endswith(".json"):
                    continue
                rel_path = _strip_base_path(full_path, clean_base)
                if not rel_path:
                    continue
                top_seg = rel_path.split("/", 1)[0].lower()
                if top_seg not in ("outputs", "profiles", "deployments", "composers", "compositions"):
                    continue
                blob_sha = str(entry.get("sha") or "")
                blob_resp = client.get(f"{self.repo_prefix}/git/blobs/{blob_sha}")
                self._raise_for_github_error(blob_resp, f"reading blob '{full_path}'")
                blob_data = blob_resp.json()
                encoding = str(blob_data.get("encoding") or "base64").lower()
                raw_content = str(blob_data.get("content") or "")
                if encoding == "base64":
                    text_content = base64.b64decode("".join(raw_content.split())).decode("utf-8")
                else:
                    text_content = raw_content
                parsed_json = json.loads(text_content)
                if isinstance(parsed_json, dict):
                    matched_files.append(
                        {
                            "full_path": full_path,
                            "rel_path": rel_path,
                            "blob_sha": blob_sha,
                            "data": parsed_json,
                        }
                    )
            return {
                "branch": resolved_branch,
                "head_sha": head_sha,
                "repo_empty": False,
                "branch_exists": True,
                "subdirectory_exists": subdir_exists,
                "files": matched_files,
            }

    def list_repo_json_files(
        self,
        branch: str = "",
        base_path: str = "",
    ) -> tuple[str, str, list[dict[str, Any]]]:
        """Return ``(resolved_branch, head_commit_sha, files_list)`` for all studio JSON files in the repo."""
        info = self.inspect_and_list_repo_json_files(branch=branch, base_path=base_path)
        return info["branch"], info["head_sha"], info["files"]

    def fetch_single_file_json(self, repo_path: str, branch: str) -> tuple[str, dict[str, Any]]:
        """Fetch and decode a single JSON file at *repo_path* on *branch* via the GitHub Contents API."""
        clean_path = "/".join(seg for seg in repo_path.strip().replace("\\", "/").split("/") if seg)
        encoded_path = "/".join(quote(seg, safe="") for seg in clean_path.split("/"))
        clean_branch = normalize_git_branch(branch)
        with self._client() as client:
            resp = client.get(
                f"{self.repo_prefix}/contents/{encoded_path}",
                params={"ref": clean_branch} if clean_branch else None,
            )
            self._raise_for_github_error(resp, f"fetching '{clean_path}' from '{clean_branch or 'default branch'}'")
            payload = resp.json()
            sha = str(payload.get("sha") or "")
            encoding = str(payload.get("encoding") or "base64").lower()
            raw_c = str(payload.get("content") or "")
            if encoding == "base64":
                decoded = base64.b64decode("".join(raw_c.split())).decode("utf-8")
            else:
                decoded = raw_c
            parsed = json.loads(decoded)
            if not isinstance(parsed, dict):
                raise ValueError(f"GitHub file '{clean_path}' does not contain a JSON object.")
            return sha, parsed

    def stage_authenticate_for_pull(
        self,
        conn_probe: dict[str, Any],
        branch: str,
        base_path: str = "",
    ) -> dict[str, Any]:
        """Stage 2 of Pull (Authentication): Validate PAT read access, target branch, and repository tree."""
        resp: httpx.Response = conn_probe["response"]
        if resp.status_code >= 400:
            self._raise_for_github_error(
                resp,
                f"authenticating against {self.organization}/{self.repository}",
                stage="authentication",
            )
        data = conn_probe["parsed"]
        repo_info = {
            "full_name": data.get("full_name") or f"{self.organization}/{self.repository}",
            "default_branch": normalize_git_branch(str(data.get("default_branch") or "main")) or "main",
            "private": bool(data.get("private", False)),
            "html_url": data.get("html_url") or f"https://github.com/{self.organization}/{self.repository}",
            "permissions": data.get("permissions") or {},
            "size": int(data.get("size") or 0),
        }
        clean_base = normalize_base_path(base_path)
        with self._client() as client:
            br_state = self._resolve_branch_state(client, branch, repo_info)
            resolved_branch = br_state["branch"]
            if br_state["repo_empty"]:
                return {
                    "repo_info": repo_info,
                    "branch": resolved_branch,
                    "head_sha": "",
                    "repo_empty": True,
                    "branch_exists": False,
                    "clean_base": clean_base,
                    "subdirectory_exists": not bool(clean_base),
                    "tree_items": [],
                }
            if not br_state["exists"]:
                avail = ", ".join(br_state["existing_branches"][:8]) or repo_info["default_branch"]
                raise GitHubSyncError(
                    f"Branch '{resolved_branch}' does not exist on {self.organization}/{self.repository} "
                    f"(available branches: {avail}). Update the Branch field or Commit & Push to create '{resolved_branch}'.",
                    stage="authentication",
                    request_method="GET",
                    request_url=f"{self.api_base_url}{self.repo_prefix}/branches",
                    status_code=404,
                    response_body=json.dumps(
                        {"requested_branch": resolved_branch, "available_branches": br_state["existing_branches"]},
                        indent=2,
                    ),
                )
            head_sha = br_state["commit_sha"]
            subdir_exists, tree_items = self._inspect_tree_subdirectory(
                client,
                br_state["tree_sha"] or head_sha,
                clean_base,
                resolved_branch,
            )
            return {
                "repo_info": repo_info,
                "branch": resolved_branch,
                "head_sha": head_sha,
                "repo_empty": False,
                "branch_exists": True,
                "clean_base": clean_base,
                "subdirectory_exists": subdir_exists,
                "tree_items": tree_items,
            }

    def stage_fetch_repo_blobs(self, pull_auth_ctx: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        """Stage 3 of Pull (Fetching): Download and decode studio JSON blobs from the Git tree."""
        clean_base = str(pull_auth_ctx.get("clean_base") or "")
        if pull_auth_ctx.get("repo_empty") or (clean_base and not pull_auth_ctx.get("subdirectory_exists", True)):
            return [], []

        tree_items: list[dict[str, Any]] = pull_auth_ctx.get("tree_items") or []
        matched_files: list[dict[str, Any]] = []
        parse_errors: list[str] = []

        with self._client() as client:
            for entry in tree_items:
                if entry.get("type") != "blob":
                    continue
                full_path = str(entry.get("path") or "")
                if not full_path.lower().endswith(".json"):
                    continue
                rel_path = _strip_base_path(full_path, clean_base)
                if not rel_path:
                    continue
                top_seg = rel_path.split("/", 1)[0].lower()
                if top_seg not in ("outputs", "profiles", "deployments", "composers", "compositions"):
                    continue
                blob_sha = str(entry.get("sha") or "")
                blob_resp = self._safe_request(
                    client,
                    "GET",
                    f"{self.repo_prefix}/git/blobs/{blob_sha}",
                    stage="fetching",
                    context=f"reading blob '{full_path}'",
                )
                self._raise_for_github_error(blob_resp, f"reading blob '{full_path}'", stage="fetching")
                blob_data = blob_resp.json()
                encoding = str(blob_data.get("encoding") or "base64").lower()
                raw_content = str(blob_data.get("content") or "")
                try:
                    if encoding == "base64":
                        text_content = base64.b64decode("".join(raw_content.split())).decode("utf-8")
                    else:
                        text_content = raw_content
                    parsed_json = json.loads(text_content)
                except Exception as exc:
                    parse_errors.append(f"{full_path}: invalid JSON ({exc})")
                    continue
                if isinstance(parsed_json, dict):
                    matched_files.append(
                        {
                            "full_path": full_path,
                            "rel_path": rel_path,
                            "blob_sha": blob_sha,
                            "data": parsed_json,
                        }
                    )
        return matched_files, parse_errors

    def stage_connect(self) -> dict[str, Any]:
        """Stage 1 (Connecting): Open HTTP connection to GitHub API and verify endpoint reachability."""
        target_url = f"{self.api_base_url}{self.repo_prefix}"
        with self._client() as client:
            resp = self._safe_request(
                client,
                "GET",
                self.repo_prefix,
                stage="connecting",
                context=f"connecting to {target_url}",
            )
            raw_body = resp.text[:1200] if resp.text else ""
            parsed: dict[str, Any] = {}
            try:
                j = resp.json()
                if isinstance(j, dict):
                    parsed = j
                    raw_body = json.dumps(j, indent=2)[:1200]
            except Exception:
                pass
            if resp.status_code >= 500:
                self._raise_for_github_error(resp, f"connecting to {target_url}", stage="connecting")
            return {
                "target_url": target_url,
                "status_code": resp.status_code,
                "headers": self._extract_diag_headers(resp),
                "raw_body": raw_body,
                "parsed": parsed,
                "response": resp,
            }

    def stage_authenticate_and_inspect(
        self,
        conn_probe: dict[str, Any],
        branch: str,
        base_path: str = "",
    ) -> dict[str, Any]:
        """Stage 2 (Authentication): Validate PAT access, target branch state, and repository subdirectory."""
        resp: httpx.Response = conn_probe["response"]
        if resp.status_code >= 400:
            self._raise_for_github_error(
                resp,
                f"authenticating against {self.organization}/{self.repository}",
                stage="authentication",
            )
        data = conn_probe["parsed"]
        repo_info = {
            "full_name": data.get("full_name") or f"{self.organization}/{self.repository}",
            "default_branch": normalize_git_branch(str(data.get("default_branch") or "main")) or "main",
            "private": bool(data.get("private", False)),
            "html_url": data.get("html_url") or f"https://github.com/{self.organization}/{self.repository}",
            "permissions": data.get("permissions") or {},
            "size": int(data.get("size") or 0),
        }
        perms = repo_info["permissions"]
        if isinstance(perms, dict) and "push" in perms and not bool(perms.get("push")):
            raise GitHubSyncError(
                f"Authenticated to '{repo_info['full_name']}', but your Personal Access Token only has read access "
                "('permissions.push' is false). Grant 'Contents: Read and write' (or 'repo' scope) to push commits.",
                stage="authentication",
                request_method="GET",
                request_url=conn_probe["target_url"],
                status_code=200,
                response_body=json.dumps({"permissions": perms}, indent=2),
                response_headers=conn_probe.get("headers"),
            )

        clean_base = normalize_base_path(base_path)
        with self._client() as client:
            br_state = self._resolve_branch_state(client, branch, repo_info)
            resolved_branch = br_state["branch"]
            parent_sha = ""
            base_tree_sha = ""
            create_new_branch_ref = False
            subdirectory_created = ""

            if br_state["exists"]:
                parent_sha = br_state["commit_sha"]
                base_tree_sha = br_state["tree_sha"]
                if clean_base:
                    subdir_exists, _ = self._inspect_tree_subdirectory(
                        client,
                        base_tree_sha or parent_sha,
                        clean_base,
                        resolved_branch,
                    )
                    if not subdir_exists:
                        subdirectory_created = clean_base
            elif not br_state["repo_empty"]:
                default_br = str(repo_info.get("default_branch") or "main")
                base_branch = (
                    default_br
                    if default_br in br_state["existing_branches"]
                    else br_state["existing_branches"][0]
                )
                base_state = self._resolve_branch_state(client, base_branch, repo_info)
                parent_sha = base_state["commit_sha"]
                base_tree_sha = base_state["tree_sha"]
                create_new_branch_ref = True
                if clean_base:
                    subdir_exists, _ = self._inspect_tree_subdirectory(
                        client,
                        base_tree_sha or parent_sha,
                        clean_base,
                        base_branch,
                    )
                    if not subdir_exists:
                        subdirectory_created = clean_base
            else:
                if clean_base:
                    subdirectory_created = clean_base

            return {
                "repo_info": repo_info,
                "branch": resolved_branch,
                "branch_exists": br_state["exists"],
                "repo_empty": br_state["repo_empty"],
                "parent_sha": parent_sha,
                "base_tree_sha": base_tree_sha,
                "create_new_branch_ref": create_new_branch_ref,
                "clean_base": clean_base,
                "subdirectory_created": subdirectory_created,
            }

    def stage_create_commit(
        self,
        auth_ctx: dict[str, Any],
        files: dict[str, str],
        commit_message: str,
    ) -> dict[str, Any]:
        """Stage 3 (Committing): Build the Git tree and atomic Git commit object (or stage empty-repo bootstrap)."""
        clean_base = str(auth_ctx.get("clean_base") or "")
        subdirectory_created = str(auth_ctx.get("subdirectory_created") or "")
        resolved_branch = str(auth_ctx["branch"])
        files_to_write = dict(files)
        if subdirectory_created:
            files_to_write.setdefault(f"{subdirectory_created}/.gitkeep", "")

        if not files_to_write:
            if clean_base:
                raise GitHubSyncError(
                    f"Subdirectory '{clean_base}' already exists on '{resolved_branch}' and no entries were selected to commit and push.",
                    stage="committing",
                )
            raise GitHubSyncError("No files selected to commit and push.", stage="committing")

        ordered_paths = sorted(files_to_write.keys())
        if auth_ctx.get("repo_empty"):
            return {
                "mode": "empty_repo_bootstrap",
                "branch": resolved_branch,
                "files_to_write": files_to_write,
                "ordered_paths": ordered_paths,
                "commit_message": commit_message,
                "subdirectory_created": subdirectory_created,
                "tree_sha": "",
                "commit_sha": "",
            }

        parent_sha = str(auth_ctx.get("parent_sha") or "")
        base_tree_sha = str(auth_ctx.get("base_tree_sha") or "")
        with self._client() as client:
            tree_entries = [
                {
                    "path": path,
                    "mode": "100644",
                    "type": "blob",
                    "content": files_to_write[path],
                }
                for path in ordered_paths
            ]
            tree_payload: dict[str, Any] = {"tree": tree_entries}
            if base_tree_sha:
                tree_payload["base_tree"] = base_tree_sha
            tree_resp = self._safe_request(
                client,
                "POST",
                f"{self.repo_prefix}/git/trees",
                stage="committing",
                context="creating Git tree",
                json=tree_payload,
            )
            self._raise_for_github_error(tree_resp, "creating Git tree", stage="committing")
            new_tree_sha = str(tree_resp.json().get("sha") or "")

            commit_payload: dict[str, Any] = {
                "message": commit_message,
                "tree": new_tree_sha,
                "parents": [parent_sha] if parent_sha else [],
            }
            commit_resp = self._safe_request(
                client,
                "POST",
                f"{self.repo_prefix}/git/commits",
                stage="committing",
                context="creating Git commit",
                json=commit_payload,
            )
            self._raise_for_github_error(commit_resp, "creating Git commit", stage="committing")
            new_commit_sha = str(commit_resp.json().get("sha") or "")
            return {
                "mode": "new_branch" if auth_ctx.get("create_new_branch_ref") else "update_branch",
                "branch": resolved_branch,
                "files_to_write": files_to_write,
                "ordered_paths": ordered_paths,
                "commit_message": commit_message,
                "subdirectory_created": subdirectory_created,
                "tree_sha": new_tree_sha,
                "commit_sha": new_commit_sha,
            }

    def stage_push_reference(self, commit_ctx: dict[str, Any]) -> dict[str, Any]:
        """Stage 4 (Pushing): Update or create ``refs/heads/{branch}`` on GitHub."""
        resolved_branch = str(commit_ctx["branch"])
        ordered_paths: list[str] = list(commit_ctx["ordered_paths"])
        commit_message = str(commit_ctx["commit_message"])
        subdirectory_created = str(commit_ctx.get("subdirectory_created") or "")
        patch_ref_url = f"{self.repo_prefix}/git/refs/heads/{quote(resolved_branch, safe='/')}"

        with self._client() as client:
            mode = commit_ctx["mode"]
            if mode == "empty_repo_bootstrap":
                files_to_write: dict[str, str] = commit_ctx["files_to_write"]
                first_path = ordered_paths[0]
                enc_first = "/".join(quote(seg, safe="") for seg in first_path.split("/"))
                init_msg = commit_message if len(ordered_paths) == 1 else f"Initialize {resolved_branch}"
                put_resp = self._safe_request(
                    client,
                    "PUT",
                    f"{self.repo_prefix}/contents/{enc_first}",
                    stage="pushing",
                    context=f"initializing repository on '{resolved_branch}'",
                    json={
                        "message": init_msg,
                        "content": base64.b64encode(files_to_write[first_path].encode("utf-8")).decode("ascii"),
                        "branch": resolved_branch,
                    },
                )
                self._raise_for_github_error(
                    put_resp,
                    f"initializing repository on '{resolved_branch}'",
                    stage="pushing",
                )
                init_commit_sha = str(((put_resp.json().get("commit") or {}).get("sha")) or "")
                if len(ordered_paths) == 1:
                    return {
                        "commit_sha": init_commit_sha,
                        "branch": resolved_branch,
                        "files_committed": ordered_paths,
                        "commit_message": commit_message,
                        "subdirectory_created": subdirectory_created,
                    }

                commit_info = self._safe_request(
                    client,
                    "GET",
                    f"{self.repo_prefix}/git/commits/{init_commit_sha}",
                    stage="pushing",
                    context="reading initial commit",
                )
                self._raise_for_github_error(commit_info, "reading initial commit", stage="pushing")
                base_tree_sha = str(((commit_info.json().get("tree") or {}).get("sha")) or "")
                tree_entries = [
                    {
                        "path": path,
                        "mode": "100644",
                        "type": "blob",
                        "content": files_to_write[path],
                    }
                    for path in ordered_paths
                ]
                tree_resp = self._safe_request(
                    client,
                    "POST",
                    f"{self.repo_prefix}/git/trees",
                    stage="pushing",
                    context="creating Git tree",
                    json={"base_tree": base_tree_sha, "tree": tree_entries},
                )
                self._raise_for_github_error(tree_resp, "creating Git tree", stage="pushing")
                new_tree_sha = str(tree_resp.json().get("sha") or "")
                commit_resp = self._safe_request(
                    client,
                    "POST",
                    f"{self.repo_prefix}/git/commits",
                    stage="pushing",
                    context="creating Git commit",
                    json={"message": commit_message, "tree": new_tree_sha, "parents": [init_commit_sha]},
                )
                self._raise_for_github_error(commit_resp, "creating Git commit", stage="pushing")
                new_commit_sha = str(commit_resp.json().get("sha") or "")
                patch_resp = self._safe_request(
                    client,
                    "PATCH",
                    patch_ref_url,
                    stage="pushing",
                    context=f"updating branch '{resolved_branch}'",
                    json={"sha": new_commit_sha, "force": False},
                )
                self._raise_for_github_error(
                    patch_resp,
                    f"updating branch '{resolved_branch}'",
                    stage="pushing",
                )
                return {
                    "commit_sha": new_commit_sha,
                    "branch": resolved_branch,
                    "files_committed": ordered_paths,
                    "commit_message": commit_message,
                    "subdirectory_created": subdirectory_created,
                }

            new_commit_sha = str(commit_ctx["commit_sha"])
            if mode == "new_branch":
                create_ref = self._safe_request(
                    client,
                    "POST",
                    f"{self.repo_prefix}/git/refs",
                    stage="pushing",
                    context=f"creating branch '{resolved_branch}'",
                    json={"ref": f"refs/heads/{resolved_branch}", "sha": new_commit_sha},
                )
                self._raise_for_github_error(
                    create_ref,
                    f"creating branch '{resolved_branch}'",
                    stage="pushing",
                )
            else:
                patch_resp = self._safe_request(
                    client,
                    "PATCH",
                    patch_ref_url,
                    stage="pushing",
                    context=f"updating branch '{resolved_branch}'",
                    json={"sha": new_commit_sha, "force": False},
                )
                self._raise_for_github_error(
                    patch_resp,
                    f"updating branch '{resolved_branch}'",
                    stage="pushing",
                )
            return {
                "commit_sha": new_commit_sha,
                "branch": resolved_branch,
                "files_committed": ordered_paths,
                "commit_message": commit_message,
                "subdirectory_created": subdirectory_created,
            }

    def commit_and_push_files(
        self,
        branch: str,
        files: dict[str, str],
        commit_message: str,
        base_path: str = "",
    ) -> dict[str, Any]:
        """Commit and push one or more UTF-8 files in a single atomic commit on *branch*,
        automatically creating *base_path* on the first push if it does not yet exist on the repository."""
        conn_probe = self.stage_connect()
        auth_ctx = self.stage_authenticate_and_inspect(conn_probe, branch=branch, base_path=base_path)
        commit_ctx = self.stage_create_commit(auth_ctx, files=files, commit_message=commit_message)
        return self.stage_push_reference(commit_ctx)


# ---------------------------------------------------------------------------
# Import / Parse Helpers (GitHub JSON -> RedisStore)
# ---------------------------------------------------------------------------


def _build_git_sync_dict(
    gh_prof: dict[str, Any],
    branch: str,
    repo_path: str,
    commit_sha: str,
    entity_kind: str,
    saved_preview: dict[str, Any],
    timestamp_key: str = "pulled_at",
) -> dict[str, Any]:
    now = utc_now_iso()
    return {
        "github_profile_id": gh_prof["id"],
        "github_profile_name": gh_prof["name"],
        "repo_full_name": f"{gh_prof['organization']}/{gh_prof['repository']}",
        "branch": branch,
        "path": repo_path,
        "commit_sha": commit_sha,
        timestamp_key: now,
        "updated": False,
        "baseline": build_entity_git_baseline(entity_kind, saved_preview),
    }


def _import_output_doc(
    store: RedisStore,
    doc: dict[str, Any],
    fallback_stem: str,
    gh_prof: dict[str, Any],
    branch: str,
    full_path: str,
    commit_sha: str,
    force_id: str | None = None,
) -> dict[str, Any]:
    raw_out = doc.get("output") if isinstance(doc.get("output"), dict) else doc
    clean_output = build_and_validate_output(raw_out)
    name = str(doc.get("name") or fallback_stem).strip() or fallback_stem
    desc = str(doc.get("description") or "").strip()
    ui_meta = dict(doc.get("ui_meta") or {})

    target_id = force_id or str(doc.get("id") or "").strip() or None
    if target_id and not store.get_output(target_id):
        # Also check if an entry with same name exists to avoid duplicate logical entries
        by_name = next((o for o in store.list_outputs() if o.get("name") == name), None)
        if by_name:
            target_id = by_name["id"]
    elif not target_id:
        by_name = next((o for o in store.list_outputs() if o.get("name") == name), None)
        if by_name:
            target_id = by_name["id"]

    preview_rec = {
        "name": name,
        "description": desc,
        "output": clean_output,
        "ui_meta": ui_meta,
    }
    gs = _build_git_sync_dict(gh_prof, branch, full_path, commit_sha, "output", preview_rec)
    return store.save_output(
        name=name,
        output_data=clean_output,
        description=desc,
        ui_meta=ui_meta,
        output_id=target_id,
        git_sync=gs,
    )


def _import_profile_doc(
    store: RedisStore,
    category: str,
    doc: dict[str, Any],
    fallback_stem: str,
    gh_prof: dict[str, Any],
    branch: str,
    full_path: str,
    commit_sha: str,
    force_id: str | None = None,
) -> dict[str, Any]:
    raw_data = doc.get("data") if isinstance(doc.get("data"), dict) else doc
    subtype_in = str(doc.get("subtype") or "").strip()
    if "name" not in raw_data and doc.get("name"):
        raw_data = {"name": doc["name"], **raw_data}
    prof_name, resolved_sub, clean_data = validate_reusable_profile(category, subtype_in, raw_data)
    display_name = str(doc.get("name") or prof_name or fallback_stem).strip() or prof_name
    desc = str(doc.get("description") or "").strip()
    ui_meta = dict(doc.get("ui_meta") or {})

    target_id = force_id or str(doc.get("id") or "").strip() or None
    existing_same_name = store.find_profile_by_name(category, display_name, subtype=resolved_sub or None)
    if existing_same_name and (not target_id or not store.get_profile(category, target_id)):
        target_id = existing_same_name["id"]

    preview_rec = {
        "category": category,
        "subtype": resolved_sub,
        "name": display_name,
        "description": desc,
        "data": clean_data,
        "ui_meta": ui_meta,
    }
    gs = _build_git_sync_dict(gh_prof, branch, full_path, commit_sha, "profile", preview_rec)
    return store.save_profile(
        category=category,
        name=display_name,
        data=clean_data,
        subtype=resolved_sub,
        description=desc,
        ui_meta=ui_meta,
        profile_id=target_id,
        git_sync=gs,
    )


def _infer_deployment_use_case(doc: dict[str, Any], path_hint: str) -> str:
    uc = str(doc.get("use_case") or "").strip().lower()
    if uc in DEPLOYMENT_USE_CASES:
        return uc
    parts = [p.lower() for p in path_hint.split("/")]
    for candidate in DEPLOYMENT_USE_CASES:
        if candidate in parts:
            return candidate
    decl = doc.get("declaration") if isinstance(doc.get("declaration"), dict) else doc
    if isinstance(decl, dict):
        if decl.get("layer4") and not decl.get("http"):
            return "stream"
        for srv in ((decl.get("http") or {}).get("servers") or []):
            for loc in srv.get("locations") or []:
                if loc.get("apigateway"):
                    return "api_gateway"
    return "reverse_proxy"


def _import_deployment_doc(
    store: RedisStore,
    use_case: str,
    doc: dict[str, Any],
    fallback_stem: str,
    gh_prof: dict[str, Any],
    branch: str,
    full_path: str,
    commit_sha: str,
    force_id: str | None = None,
) -> dict[str, Any]:
    name = str(doc.get("name") or fallback_stem).strip() or fallback_stem
    desc = str(doc.get("description") or "").strip()
    ui_state = copy.deepcopy(doc.get("ui_state")) if isinstance(doc.get("ui_state"), dict) else {}
    raw_decl = doc.get("declaration") if isinstance(doc.get("declaration"), dict) else (
        doc if ("http" in doc or "layer4" in doc) else {}
    )

    compiled_decl: dict[str, Any] = {}
    if ui_state:
        try:
            compiled_decl = resolve_deployment_declaration(
                {"use_case": use_case, "ui_state": ui_state, "declaration": raw_decl},
                store,
            )
        except Exception:
            compiled_decl = {}
    if not compiled_decl and raw_decl:
        validated = Declaration.model_validate(raw_decl)
        compiled_decl = validated.model_dump(exclude_none=True)
    if not compiled_decl:
        raise ValueError(f"Deployment '{name}' in '{full_path}' has neither valid ui_state nor declaration.")

    target_id = force_id or str(doc.get("id") or "").strip() or None
    by_name = next(
        (d for d in store.list_deployments(use_case) if d.get("name") == name),
        None,
    )
    if by_name and (not target_id or not store.get_deployment(target_id)):
        target_id = by_name["id"]

    preview_rec = {
        "name": name,
        "description": desc,
        "use_case": use_case,
        "declaration": compiled_decl,
        "ui_state": ui_state,
    }
    gs = _build_git_sync_dict(gh_prof, branch, full_path, commit_sha, "deployment", preview_rec)
    return store.save_deployment(
        name=name,
        use_case=use_case,
        declaration=compiled_decl,
        ui_state=ui_state,
        description=desc,
        deployment_id=target_id,
        git_sync=gs,
    )


def _import_composer_doc(
    store: RedisStore,
    doc: dict[str, Any],
    fallback_stem: str,
    gh_prof: dict[str, Any],
    branch: str,
    full_path: str,
    commit_sha: str,
    force_id: str | None = None,
) -> dict[str, Any]:
    name = str(doc.get("name") or fallback_stem).strip() or fallback_stem
    desc = str(doc.get("description") or "").strip()
    out_id = str(doc.get("output_id") or "").strip()
    out_name = str(doc.get("output_name") or "").strip()
    dep_id = str(doc.get("deployment_id") or "").strip()
    dep_name = str(doc.get("deployment_name") or "").strip()

    if (not out_id or not store.get_output(out_id)) and out_name:
        matched_out = next((o for o in store.list_outputs() if o.get("name") == out_name), None)
        if matched_out:
            out_id = matched_out["id"]

    if (not dep_id or not store.get_deployment(dep_id)) and dep_name:
        matched_dep = next((d for d in store.list_deployments() if d.get("name") == dep_name), None)
        if matched_dep:
            dep_id = matched_dep["id"]

    resolved_out = store.get_output(out_id) if out_id else None
    resolved_dep = store.get_deployment(dep_id) if dep_id else None

    target_id = force_id or str(doc.get("id") or "").strip() or None
    by_name = next((c for c in store.list_compositions() if c.get("name") == name), None)
    if by_name and (not target_id or not store.get_composition(target_id)):
        target_id = by_name["id"]

    dapi_url = str(doc.get("dapi_url") or "").strip()
    config_uid = str(doc.get("config_uid") or "").strip()
    license_id_in = str(doc.get("license_id") or "").strip()
    license_name_in = str(doc.get("license_name") or "").strip()
    resolved_lic_id = license_id_in
    if not resolved_lic_id and license_name_in:
        lic_match = store.resolve_license(license_name_in)
        if lic_match:
            resolved_lic_id = lic_match["id"]

    preview_rec = {
        "name": name,
        "description": desc,
        "output_id": resolved_out["id"] if resolved_out else out_id,
        "deployment_id": resolved_dep["id"] if resolved_dep else dep_id,
        "license_id": resolved_lic_id,
        "dapi_url": dapi_url,
        "config_uid": config_uid,
    }
    gs = _build_git_sync_dict(gh_prof, branch, full_path, commit_sha, "composition", preview_rec)
    return store.save_composition(
        name=name,
        output_id=out_id,
        deployment_id=dep_id,
        description=desc,
        dapi_url=dapi_url,
        config_uid=config_uid,
        license_id=resolved_lic_id if resolved_lic_id else (None if license_name_in else ""),
        license_name=license_name_in or None,
        composition_id=target_id,
        git_sync=gs,
    )


# ---------------------------------------------------------------------------
# Public Operations: Pull, Resync Single Entry, List Push Candidates, Commit & Push
# ---------------------------------------------------------------------------


def verify_github_profile_connection(store: RedisStore, github_profile_id: str) -> dict[str, Any]:
    """Verify credentials, target branch, and optional subdirectory state for a saved GitHub profile."""
    gh_prof = store.get_github_profile(github_profile_id, mask_secrets=False)
    if not gh_prof:
        raise ValueError(f"GitHub profile '{github_profile_id}' not found.")
    if not gh_prof.get("organization") or not gh_prof.get("repository") or not gh_prof.get("pat"):
        raise ValueError("Organization, Repository, and Personal Access Token (PAT) are required.")
    client = GitHubRestClient(
        organization=gh_prof["organization"],
        repository=gh_prof["repository"],
        pat=gh_prof["pat"],
        api_base_url=gh_prof.get("api_base_url", "https://api.github.com"),
    )
    return client.verify_repository(
        branch=gh_prof.get("branch", "main"),
        base_path=gh_prof.get("base_path", ""),
    )


def _clean_github_org_and_repo(raw_org: str, raw_repo: str) -> tuple[str, str]:
    clean_org = (raw_org or "").strip().strip("/")
    for gh_prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if clean_org.lower().startswith(gh_prefix):
            clean_org = clean_org[len(gh_prefix) :].strip("/")
    clean_repo = (raw_repo or "").strip().strip("/")
    for gh_prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if clean_repo.lower().startswith(gh_prefix):
            clean_repo = clean_repo[len(gh_prefix) :].strip("/")
    if "/" in clean_repo and clean_org and clean_repo.lower().startswith(f"{clean_org.lower()}/"):
        clean_repo = clean_repo[len(clean_org) + 1 :].strip("/")
    if clean_repo.endswith(".git"):
        clean_repo = clean_repo[:-4]
    return clean_org, clean_repo


async def execute_verify_stepwise_async(
    store: RedisStore,
    *,
    github_profile_id: str = "",
    organization: str = "",
    repository: str = "",
    pat: str = "",
    branch: str = "main",
    base_path: str = "",
    api_base_url: str = "https://api.github.com",
    on_stage: Callable[[str, str, str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the 4-stage GitHub Verify Repo & PAT workflow (Connecting -> Authentication -> Checking Branch -> Checking Subdirectory & Layout),
    reporting live step transitions and timestamped execution logs on the main asyncio loop."""

    def _ts() -> str:
        return datetime.now(timezone.utc).strftime("%H:%M:%S")

    def _emit_log(tag: str, text: str) -> None:
        if callable(on_log):
            on_log(f"[{_ts()}] [{tag}] {text}")

    def _emit_stage(stage_key: str, status: str, detail: str) -> None:
        if callable(on_stage):
            on_stage(stage_key, status, detail)

    active_stage = "connecting"
    try:
        existing = (
            store.get_github_profile(github_profile_id, mask_secrets=False)
            if (github_profile_id or "").strip()
            else None
        )
        raw_org = organization if organization != "" else str((existing or {}).get("organization") or "")
        raw_repo = repository if repository != "" else str((existing or {}).get("repository") or "")
        clean_org, clean_repo = _clean_github_org_and_repo(raw_org, raw_repo)

        raw_pat = (pat or "").strip()
        if existing and (not raw_pat or is_masked_token(raw_pat)):
            resolved_pat = str(existing.get("pat") or "").strip()
        else:
            resolved_pat = raw_pat

        target_branch = (
            normalize_git_branch(str(branch or (existing or {}).get("branch") or "main")) or "main"
        )
        clean_base = normalize_base_path(
            str(base_path if base_path != "" else ((existing or {}).get("base_path") or ""))
        )
        api_base = (
            str(api_base_url or (existing or {}).get("api_base_url") or "https://api.github.com")
            .strip()
            .rstrip("/")
        )
        repo_slug = f"{clean_org}/{clean_repo}" if (clean_org and clean_repo) else "(unspecified repository)"

        # Stage 1: Connecting
        active_stage = "connecting"
        _emit_stage("connecting", "running", f"Connecting to {api_base} ({repo_slug})...")
        await asyncio.sleep(0)
        if not clean_org or not clean_repo:
            raise GitHubSyncError(
                "GitHub Organization/Owner and Repository Name are required before verifying.",
                stage="connecting",
            )
        client = GitHubRestClient(
            organization=clean_org,
            repository=clean_repo,
            pat=resolved_pat,
            api_base_url=api_base,
        )
        _emit_log("CONNECT", f"Opening HTTPS connection to {api_base}/repos/{repo_slug}")
        conn_probe = await asyncio.to_thread(client.stage_connect)
        _emit_log(
            "CONNECT",
            f"Endpoint reachable — GET {conn_probe['target_url']} responded HTTP {conn_probe['status_code']}",
        )
        _emit_stage("connecting", "done", f"Connected to {api_base} (HTTP {conn_probe['status_code']})")

        # Stage 2: Authentication
        active_stage = "authentication"
        _emit_stage(
            "authentication",
            "running",
            f"Validating Personal Access Token and repository permissions on {repo_slug}...",
        )
        _emit_log("AUTH", f"Verifying Personal Access Token against {repo_slug}")
        await asyncio.sleep(0)
        if not resolved_pat:
            raise GitHubSyncError(
                "Personal Access Token (PAT) is required to authenticate and verify repository access.",
                stage="authentication",
            )
        if int(conn_probe["status_code"]) >= 400:
            client._raise_for_github_error(
                conn_probe["response"],
                f"authenticating against {repo_slug}",
                stage="authentication",
            )
        parsed = conn_probe.get("parsed") or {}
        repo_info = {
            "full_name": parsed.get("full_name") or repo_slug,
            "default_branch": normalize_git_branch(str(parsed.get("default_branch") or "main")) or "main",
            "private": bool(parsed.get("private", False)),
            "html_url": parsed.get("html_url") or f"https://github.com/{repo_slug}",
            "permissions": parsed.get("permissions") or {},
        }
        vis_txt = "Private" if repo_info["private"] else "Public"
        perms = repo_info["permissions"] if isinstance(repo_info["permissions"], dict) else {}
        perm_list = [p for p in ("pull", "push", "admin") if perms.get(p)]
        perm_sfx = f" · permissions: {', '.join(perm_list)}" if perm_list else ""
        auth_summary = f"Authenticated · {repo_info['full_name']} ({vis_txt}{perm_sfx})"
        _emit_log("AUTH", auth_summary)
        _emit_stage("authentication", "done", auth_summary)

        # Stage 3: Checking Branch
        active_stage = "checking_branch"
        _emit_stage(
            "checking_branch",
            "running",
            f"Checking target branch '{target_branch}' and HEAD commit...",
        )
        _emit_log("CHECK", f"Resolving branch '{target_branch}' on {repo_info['full_name']}")
        await asyncio.sleep(0)
        br_state = await asyncio.to_thread(client.stage_verify_branch, repo_info, target_branch)
        resolved_branch = str(br_state["branch"])
        advisories: list[str] = []
        if "push" in perms and not bool(perms.get("push")):
            warn_ro = (
                "Personal Access Token has read access ('pull') without write access ('permissions.push' is false). "
                "Pull will work, but Commit & Push requires 'Contents: Read and write'."
            )
            advisories.append(warn_ro)
            _emit_log("WARN", warn_ro)

        if br_state["repo_empty"]:
            br_detail = f"Repository is empty (0 commits) — branch '{resolved_branch}' will be initialized on first push"
            _emit_log("CHECK", br_detail)
        elif br_state["exists"]:
            head_short = str(br_state["commit_sha"] or "")[:8]
            br_detail = (
                f"Branch '{resolved_branch}' verified (@ {head_short})"
                if head_short
                else f"Branch '{resolved_branch}' verified"
            )
            _emit_log("CHECK", f"Branch '{resolved_branch}' exists · HEAD={head_short or 'n/a'}")
        else:
            avail = ", ".join(br_state.get("existing_branches") or [repo_info["default_branch"]])
            br_detail = (
                f"Branch '{resolved_branch}' does not exist yet (available: {avail}) — Commit & Push will create it"
            )
            advisories.append(
                f"Target branch '{resolved_branch}' does not exist yet on {repo_info['full_name']} "
                f"(available branches: {avail}). Commit & Push will create '{resolved_branch}' automatically."
            )
            _emit_log("WARN", br_detail)
        _emit_stage("checking_branch", "done", br_detail)

        # Stage 4: Checking Subdirectory & Layout
        active_stage = "checking_path"
        scope_path_lbl = f"/{clean_base}" if clean_base else "/ (repository root)"
        _emit_stage(
            "checking_path",
            "running",
            f"Checking repository tree and path '{scope_path_lbl}'...",
        )
        _emit_log("CHECK", f"Inspecting Git tree at '{scope_path_lbl}'")
        await asyncio.sleep(0)
        subdir_exists, json_count = await asyncio.to_thread(client.stage_verify_path, br_state, clean_base)
        if not br_state["exists"]:
            path_detail = (
                f"Subdirectory '/{clean_base}' will be created during the first push"
                if clean_base
                else "Repository root ready for initial push"
            )
        elif clean_base and not subdir_exists:
            path_detail = f"Subdirectory '/{clean_base}' does not exist yet — will be created during the first push"
        elif clean_base:
            path_detail = f"Subdirectory '/{clean_base}' verified ({json_count} Studio JSON file(s) found)"
        else:
            path_detail = f"Repository root verified ({json_count} Studio JSON file(s) found)"
        _emit_log("CHECK", path_detail)
        _emit_stage("checking_path", "done", path_detail)

        if br_state["repo_empty"]:
            sub_part = f" and subdirectory '{clean_base}'" if clean_base else ""
            summary_msg = (
                f"Connected to {repo_info['full_name']} ({vis_txt}). Repository is currently empty — "
                f"branch '{resolved_branch}'{sub_part} will be created during the first push."
            )
        elif not br_state["exists"]:
            avail = ", ".join(br_state.get("existing_branches") or [repo_info["default_branch"]])
            summary_msg = (
                f"Connected to {repo_info['full_name']} ({vis_txt}), but branch '{resolved_branch}' does not exist yet "
                f"(available branches: {avail}). Commit & Push will create '{resolved_branch}' automatically."
            )
        else:
            sha_short = str(br_state.get("commit_sha") or "")[:8]
            sha_sfx = f" @ {sha_short}" if sha_short else ""
            summary_msg = f"Connected to {repo_info['full_name']} ({vis_txt}, branch '{resolved_branch}' verified{sha_sfx})"
            if clean_base:
                if subdir_exists:
                    summary_msg = f"{summary_msg} • Subdirectory '{clean_base}' exists ({json_count} Studio JSON file(s))"
                else:
                    summary_msg = (
                        f"{summary_msg} • Subdirectory '{clean_base}' does not exist yet "
                        "and will be created during the first push"
                    )
            else:
                summary_msg = f"{summary_msg} • {json_count} Studio JSON file(s) in repository"

        _emit_log("DONE", summary_msg)
        return {
            "full_name": repo_info["full_name"],
            "default_branch": repo_info["default_branch"],
            "private": repo_info["private"],
            "html_url": repo_info["html_url"],
            "permissions": repo_info["permissions"],
            "branch": resolved_branch,
            "branch_exists": br_state["exists"],
            "repo_empty": br_state["repo_empty"],
            "head_sha": br_state["commit_sha"],
            "existing_branches": br_state["existing_branches"],
            "base_path": clean_base,
            "subdirectory_exists": subdir_exists,
            "studio_json_count": json_count,
            "warnings": advisories,
            "summary": summary_msg,
        }

    except Exception as exc:
        err_stage = getattr(exc, "stage", "") or active_stage
        _emit_stage(err_stage, "error", str(exc))
        _emit_log("ERROR", str(exc))
        if isinstance(exc, GitHubSyncError):
            for ev_line in exc.format_evidence().splitlines():
                _emit_log("EVIDENCE", ev_line)
            raise
        raise GitHubSyncError(str(exc), stage=err_stage) from exc


def _import_pulled_files_into_redis(
    store: RedisStore,
    gh_prof: dict[str, Any],
    resolved_branch: str,
    head_sha: str,
    clean_base: str,
    subdir_exists: bool,
    repo_files: list[dict[str, Any]],
    initial_errors: list[str] | None = None,
    on_log: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Import downloaded GitHub JSON files into local Redis and update profile sync metadata."""
    github_profile_id = gh_prof["id"]
    output_files: list[dict[str, Any]] = []
    profile_files: list[tuple[str, dict[str, Any]]] = []
    deployment_files: list[tuple[str, dict[str, Any]]] = []
    composer_files: list[dict[str, Any]] = []

    for f_entry in repo_files:
        rel_path = str(f_entry["rel_path"])
        parts = rel_path.split("/")
        top = parts[0].lower()
        doc = f_entry["data"]
        if top == "outputs":
            output_files.append(f_entry)
        elif top == "profiles":
            cat = parts[1].lower() if len(parts) >= 3 else str(doc.get("category") or "").lower()
            if cat in PROFILE_CATEGORIES:
                profile_files.append((cat, f_entry))
        elif top == "deployments":
            uc = _infer_deployment_use_case(doc, rel_path)
            deployment_files.append((uc, f_entry))
        elif top in ("composers", "compositions"):
            composer_files.append(f_entry)

    # Sort profiles so server authentication is imported before dependent SoT WAF/TLS/njs profiles
    profile_files.sort(key=lambda pair: (0 if pair[0] == "authentication" else 1, pair[0]))

    imported_outputs: list[str] = []
    imported_profiles: list[str] = []
    imported_deployments: list[str] = []
    imported_composers: list[str] = []
    errors: list[str] = list(initial_errors or [])

    for f_entry in output_files:
        stem = f_entry["rel_path"].rsplit("/", 1)[-1].removesuffix(".json")
        try:
            saved = _import_output_doc(
                store, f_entry["data"], stem, gh_prof, resolved_branch, f_entry["full_path"], head_sha
            )
            imported_outputs.append(saved["name"])
            if callable(on_log):
                on_log("IMPORT", f"Imported Output Profile '{saved['name']}' <- {f_entry['full_path']}")
        except Exception as exc:
            err_msg = f"{f_entry['full_path']}: {exc}"
            errors.append(err_msg)
            if callable(on_log):
                on_log("WARN", f"Skipped {err_msg}")

    for cat, f_entry in profile_files:
        stem = f_entry["rel_path"].rsplit("/", 1)[-1].removesuffix(".json")
        if "__" in stem:
            stem = stem.split("__", 1)[1]
        try:
            saved = _import_profile_doc(
                store, cat, f_entry["data"], stem, gh_prof, resolved_branch, f_entry["full_path"], head_sha
            )
            imported_profiles.append(f"{cat}/{saved['name']}")
            if callable(on_log):
                on_log("IMPORT", f"Imported Profile '{cat}/{saved['name']}' <- {f_entry['full_path']}")
        except Exception as exc:
            err_msg = f"{f_entry['full_path']}: {exc}"
            errors.append(err_msg)
            if callable(on_log):
                on_log("WARN", f"Skipped {err_msg}")

    for uc, f_entry in deployment_files:
        stem = f_entry["rel_path"].rsplit("/", 1)[-1].removesuffix(".json")
        try:
            saved = _import_deployment_doc(
                store, uc, f_entry["data"], stem, gh_prof, resolved_branch, f_entry["full_path"], head_sha
            )
            imported_deployments.append(f"{uc}/{saved['name']}")
            if callable(on_log):
                on_log("IMPORT", f"Imported Deployment '{uc}/{saved['name']}' <- {f_entry['full_path']}")
        except Exception as exc:
            err_msg = f"{f_entry['full_path']}: {exc}"
            errors.append(err_msg)
            if callable(on_log):
                on_log("WARN", f"Skipped {err_msg}")

    for f_entry in composer_files:
        stem = f_entry["rel_path"].rsplit("/", 1)[-1].removesuffix(".json")
        try:
            saved = _import_composer_doc(
                store, f_entry["data"], stem, gh_prof, resolved_branch, f_entry["full_path"], head_sha
            )
            imported_composers.append(saved["name"])
            if callable(on_log):
                on_log("IMPORT", f"Imported Full Composer '{saved['name']}' <- {f_entry['full_path']}")
        except Exception as exc:
            err_msg = f"{f_entry['full_path']}: {exc}"
            errors.append(err_msg)
            if callable(on_log):
                on_log("WARN", f"Skipped {err_msg}")

    total_pulled = (
        len(imported_outputs)
        + len(imported_profiles)
        + len(imported_deployments)
        + len(imported_composers)
    )
    summary_txt = (
        f"Pulled {total_pulled} object(s) from {gh_prof['organization']}/{gh_prof['repository']}@{resolved_branch} "
        f"({len(imported_outputs)} outputs, {len(imported_profiles)} profiles, "
        f"{len(imported_deployments)} deployments, {len(imported_composers)} composers)"
    )
    if clean_base and not subdir_exists:
        summary_txt = f"{summary_txt} — subdirectory '{clean_base}' does not exist yet and will be created on the first push"
    store.update_github_profile_sync_meta(
        github_profile_id,
        last_pull_at=utc_now_iso(),
        last_commit_sha=head_sha,
        last_sync_summary=summary_txt,
        branch=resolved_branch,
    )
    return {
        "github_profile_id": github_profile_id,
        "repository": f"{gh_prof['organization']}/{gh_prof['repository']}",
        "branch": resolved_branch,
        "base_path": clean_base,
        "subdirectory_exists": subdir_exists,
        "commit_sha": head_sha,
        "total_pulled": total_pulled,
        "outputs": imported_outputs,
        "profiles": imported_profiles,
        "deployments": imported_deployments,
        "composers": imported_composers,
        "errors": errors,
        "summary": summary_txt,
    }


def pull_github_profile_to_redis(store: RedisStore, github_profile_id: str) -> dict[str, Any]:
    """Pull Output Profiles, Profiles, Deployments, and Full Composers from GitHub into local Redis."""
    gh_prof = store.get_github_profile(github_profile_id, mask_secrets=False)
    if not gh_prof:
        raise GitHubSyncError(f"GitHub profile '{github_profile_id}' not found.", stage="connecting")
    if not gh_prof.get("enabled", True):
        raise GitHubSyncError(
            f"GitHub profile '{gh_prof['name']}' is disabled. Enable it before pulling.",
            stage="connecting",
        )

    clean_base = normalize_base_path(gh_prof.get("base_path", ""))
    client = GitHubRestClient(
        organization=gh_prof["organization"],
        repository=gh_prof["repository"],
        pat=gh_prof["pat"],
        api_base_url=gh_prof.get("api_base_url", "https://api.github.com"),
    )
    conn_probe = client.stage_connect()
    pull_auth = client.stage_authenticate_for_pull(
        conn_probe,
        branch=gh_prof.get("branch", "main"),
        base_path=clean_base,
    )
    repo_files, parse_errors = client.stage_fetch_repo_blobs(pull_auth)
    return _import_pulled_files_into_redis(
        store,
        gh_prof,
        pull_auth["branch"],
        pull_auth["head_sha"],
        clean_base,
        bool(pull_auth.get("subdirectory_exists", True)),
        repo_files,
        initial_errors=parse_errors,
    )


async def execute_pull_stepwise_async(
    store: RedisStore,
    github_profile_id: str,
    on_stage: Callable[[str, str, str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the 4-stage GitHub Pull workflow (Connecting -> Authentication -> Fetching -> Importing),
    reporting live step transitions and timestamped execution logs on the main asyncio loop."""

    def _ts() -> str:
        return datetime.now(timezone.utc).strftime("%H:%M:%S")

    def _emit_log(tag: str, text: str) -> None:
        if callable(on_log):
            on_log(f"[{_ts()}] [{tag}] {text}")

    def _emit_stage(stage_key: str, status: str, detail: str) -> None:
        if callable(on_stage):
            on_stage(stage_key, status, detail)

    active_stage = "connecting"
    try:
        gh_prof = store.get_github_profile(github_profile_id, mask_secrets=False)
        if not gh_prof:
            raise GitHubSyncError(f"GitHub profile '{github_profile_id}' not found.", stage="connecting")
        if not gh_prof.get("enabled", True):
            raise GitHubSyncError(
                f"GitHub profile '{gh_prof['name']}' is disabled. Enable it before pulling.",
                stage="connecting",
            )

        api_base = str(gh_prof.get("api_base_url") or "https://api.github.com").rstrip("/")
        repo_slug = f"{gh_prof['organization']}/{gh_prof['repository']}"
        target_branch = normalize_git_branch(str(gh_prof.get("branch") or "main")) or "main"
        clean_base = normalize_base_path(str(gh_prof.get("base_path") or ""))

        client = GitHubRestClient(
            organization=gh_prof["organization"],
            repository=gh_prof["repository"],
            pat=gh_prof["pat"],
            api_base_url=api_base,
        )

        # Stage 1: Connecting
        active_stage = "connecting"
        _emit_stage("connecting", "running", f"Connecting to {api_base} ({repo_slug})...")
        _emit_log("CONNECT", f"Opening HTTPS connection to {api_base}/repos/{repo_slug}")
        await asyncio.sleep(0)
        conn_probe = await asyncio.to_thread(client.stage_connect)
        _emit_log(
            "CONNECT",
            f"Endpoint reachable — GET {conn_probe['target_url']} responded HTTP {conn_probe['status_code']}",
        )
        _emit_stage("connecting", "done", f"Connected to {api_base} (HTTP {conn_probe['status_code']})")

        # Stage 2: Authentication
        active_stage = "authentication"
        _emit_stage(
            "authentication",
            "running",
            f"Validating Personal Access Token and inspecting branch '{target_branch}'...",
        )
        _emit_log("AUTH", f"Verifying PAT access and resolving branch '{target_branch}' on {repo_slug}")
        await asyncio.sleep(0)
        pull_auth = await asyncio.to_thread(
            client.stage_authenticate_for_pull,
            conn_probe,
            target_branch,
            clean_base,
        )
        resolved_branch = str(pull_auth["branch"])
        if pull_auth["repo_empty"]:
            auth_txt = f"Authenticated · repository '{repo_slug}' is currently empty (0 commits)"
            _emit_log("AUTH", auth_txt)
        else:
            head_short = str(pull_auth["head_sha"])[:8]
            auth_txt = f"Authenticated · branch '{resolved_branch}' verified (@ {head_short})"
            _emit_log("AUTH", f"PAT verified · branch '{resolved_branch}' HEAD={head_short}")
            if clean_base and not pull_auth.get("subdirectory_exists", True):
                _emit_log(
                    "AUTH",
                    f"Subdirectory '{clean_base}' does not exist yet on '{resolved_branch}' — 0 remote files to fetch",
                )
        _emit_stage("authentication", "done", auth_txt)

        # Stage 3: Fetching
        active_stage = "fetching"
        scope_lbl = f"{repo_slug}@{resolved_branch}" + (f":/{clean_base}" if clean_base else "")
        _emit_stage("fetching", "running", f"Scanning Git tree and downloading JSON blobs from {scope_lbl}...")
        _emit_log("FETCH", f"Scanning repository tree for outputs/, profiles/, deployments/, and composers/ under {scope_lbl}")
        await asyncio.sleep(0)
        repo_files, parse_errors = await asyncio.to_thread(client.stage_fetch_repo_blobs, pull_auth)
        for f_entry in repo_files:
            _emit_log(
                "FETCH",
                f"Downloaded {f_entry['full_path']} (blob {str(f_entry['blob_sha'])[:8]})",
            )
        for p_err in parse_errors:
            _emit_log("WARN", f"Skipped malformed JSON: {p_err}")
        _emit_stage("fetching", "done", f"Downloaded {len(repo_files)} configuration JSON file(s)")

        # Stage 4: Importing to Redis
        active_stage = "importing"
        _emit_stage("importing", "running", f"Validating and importing {len(repo_files)} file(s) into local Redis...")
        _emit_log("IMPORT", f"Importing {len(repo_files)} object(s) into local Redis store...")
        await asyncio.sleep(0)
        final_res = _import_pulled_files_into_redis(
            store,
            gh_prof,
            resolved_branch,
            str(pull_auth["head_sha"]),
            clean_base,
            bool(pull_auth.get("subdirectory_exists", True)),
            repo_files,
            initial_errors=parse_errors,
            on_log=_emit_log,
        )
        _emit_log("DONE", final_res["summary"])
        _emit_stage(
            "importing",
            "done",
            f"Imported {final_res['total_pulled']} object(s) into local Redis",
        )
        return final_res

    except Exception as exc:
        err_stage = getattr(exc, "stage", "") or active_stage
        _emit_stage(err_stage, "error", str(exc))
        _emit_log("ERROR", str(exc))
        if isinstance(exc, GitHubSyncError):
            for ev_line in exc.format_evidence().splitlines():
                _emit_log("EVIDENCE", ev_line)
            raise
        raise GitHubSyncError(str(exc), stage=err_stage) from exc


def resync_entity_from_github(
    store: RedisStore,
    entity_type: str,
    entity_id: str,
    category: str = "",
) -> dict[str, Any]:
    """Discard local Redis edits on a single entity and restore its authoritative version from GitHub."""
    etype = (entity_type or "").strip().lower()
    if etype == "output":
        rec = store.get_output(entity_id)
    elif etype == "profile":
        rec = store.get_profile(category, entity_id)
    elif etype == "deployment":
        rec = store.get_deployment(entity_id)
    elif etype == "composition":
        rec = store.get_composition(entity_id)
    else:
        raise ValueError(f"Unsupported entity_type '{entity_type}'.")

    if not rec:
        raise ValueError(f"{etype.capitalize()} '{entity_id}' not found in Redis.")

    gs = rec.get("git_sync")
    if not isinstance(gs, dict):
        raise ValueError(f"'{rec.get('name', entity_id)}' was not pulled from GitHub and has no Git baseline to resync.")

    gh_id = str(gs.get("github_profile_id") or "")
    gh_prof = store.get_github_profile(gh_id, mask_secrets=False) if gh_id else None
    if gh_prof and not gh_prof.get("enabled", True):
        raise ValueError(
            f"GitHub profile '{gh_prof['name']}' is currently disabled. Enable it in Source of Truth -> GitHub to resync."
        )

    repo_path = str(gs.get("path") or "")
    branch = str(gs.get("branch") or (gh_prof or {}).get("branch") or "main")
    commit_sha = str(gs.get("commit_sha") or "")
    remote_doc: dict[str, Any] | None = None

    if gh_prof and repo_path and gh_prof.get("pat"):
        client = GitHubRestClient(
            organization=gh_prof["organization"],
            repository=gh_prof["repository"],
            pat=gh_prof["pat"],
            api_base_url=gh_prof.get("api_base_url", "https://api.github.com"),
        )
        blob_sha, remote_doc = client.fetch_single_file_json(repo_path, branch)
        if blob_sha:
            commit_sha = blob_sha

    if remote_doc is None:
        baseline = gs.get("baseline")
        if not isinstance(baseline, dict):
            raise ValueError("Unable to resync: remote GitHub profile is unavailable and no baseline snapshot exists.")
        remote_doc = copy.deepcopy(baseline)

    synth_gh = gh_prof or {
        "id": gh_id,
        "name": str(gs.get("github_profile_name") or "GitHub"),
        "organization": str(gs.get("repo_full_name") or "org/repo").split("/", 1)[0],
        "repository": str(gs.get("repo_full_name") or "org/repo").split("/", 1)[-1],
    }
    stem = str(remote_doc.get("name") or rec.get("name") or "item")

    if etype == "output":
        return _import_output_doc(store, remote_doc, stem, synth_gh, branch, repo_path, commit_sha, force_id=rec["id"])
    if etype == "profile":
        eff_cat = category or str(rec.get("category") or "")
        return _import_profile_doc(
            store, eff_cat, remote_doc, stem, synth_gh, branch, repo_path, commit_sha, force_id=rec["id"]
        )
    if etype == "deployment":
        uc = str(remote_doc.get("use_case") or rec.get("use_case") or "reverse_proxy")
        return _import_deployment_doc(
            store, uc, remote_doc, stem, synth_gh, branch, repo_path, commit_sha, force_id=rec["id"]
        )
    return _import_composer_doc(store, remote_doc, stem, synth_gh, branch, repo_path, commit_sha, force_id=rec["id"])


def collect_all_redis_entities(store: RedisStore) -> list[dict[str, Any]]:
    """Enumerate all Outputs, Profiles, Deployments, and Composers in Redis with their Git sync status."""
    items: list[dict[str, Any]] = []

    for out in store.list_outputs():
        gs = out.get("git_sync") if isinstance(out.get("git_sync"), dict) else None
        items.append(
            {
                "key": f"output::{out['id']}",
                "entity_type": "output",
                "category": "",
                "use_case": "",
                "id": out["id"],
                "name": out["name"],
                "group_label": "Output Profile",
                "git_sync": gs,
                "record": out,
            }
        )

    for cat in PROFILE_CATEGORIES:
        for prof in store.list_profiles(cat):
            gs = prof.get("git_sync") if isinstance(prof.get("git_sync"), dict) else None
            items.append(
                {
                    "key": f"profile:{cat}:{prof['id']}",
                    "entity_type": "profile",
                    "category": cat,
                    "use_case": "",
                    "id": prof["id"],
                    "name": prof["name"],
                    "group_label": f"Profile ({cat})",
                    "git_sync": gs,
                    "record": prof,
                }
            )

    for dep in store.list_deployments():
        gs = dep.get("git_sync") if isinstance(dep.get("git_sync"), dict) else None
        uc = str(dep.get("use_case") or "")
        items.append(
            {
                "key": f"deployment::{dep['id']}",
                "entity_type": "deployment",
                "category": "",
                "use_case": uc,
                "id": dep["id"],
                "name": dep["name"],
                "group_label": f"Deployment ({uc})",
                "git_sync": gs,
                "record": dep,
            }
        )

    for comp in store.list_compositions():
        gs = comp.get("git_sync") if isinstance(comp.get("git_sync"), dict) else None
        items.append(
            {
                "key": f"composition::{comp['id']}",
                "entity_type": "composition",
                "category": "",
                "use_case": "",
                "id": comp["id"],
                "name": comp["name"],
                "group_label": "Full Composer",
                "git_sync": gs,
                "record": comp,
            }
        )
    return items


def list_push_candidates_for_github_profile(
    store: RedisStore,
    github_profile_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """Partition Redis entities into ``updated`` (modified since pull from *github_profile_id* OR newly created
    locally while GitHub is configured and flagged ``pending_push``) and ``other_local``."""
    updated: list[dict[str, Any]] = []
    other_local: list[dict[str, Any]] = []
    for item in collect_all_redis_entities(store):
        gs = item.get("git_sync")
        if (
            isinstance(gs, dict)
            and gs.get("updated")
            and (gs.get("github_profile_id") == github_profile_id or gs.get("pending_push"))
        ):
            updated.append(item)
        else:
            other_local.append(item)
    return {"updated": updated, "other_local": other_local}


def _prepare_push_plan(
    store: RedisStore,
    github_profile_id: str,
    selected_keys: list[str] | None = None,
    include_all_local: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str], dict[str, str], str, str]:
    gh_prof = store.get_github_profile(github_profile_id, mask_secrets=False)
    if not gh_prof:
        raise GitHubSyncError(f"GitHub profile '{github_profile_id}' not found.", stage="connecting")
    if not gh_prof.get("enabled", True):
        raise GitHubSyncError(
            f"GitHub profile '{gh_prof['name']}' is disabled. Enable it before pushing.",
            stage="connecting",
        )

    all_entities = collect_all_redis_entities(store)
    by_key = {it["key"]: it for it in all_entities}

    if selected_keys is not None:
        chosen = [by_key[k] for k in selected_keys if k in by_key]
    elif include_all_local:
        chosen = all_entities
    else:
        chosen = [
            it
            for it in all_entities
            if isinstance(it.get("git_sync"), dict)
            and it["git_sync"].get("updated")
            and (
                it["git_sync"].get("github_profile_id") == github_profile_id
                or it["git_sync"].get("pending_push")
            )
        ]

    base_path = normalize_base_path(str(gh_prof.get("base_path") or ""))
    if not chosen and not base_path:
        raise GitHubSyncError("No entries selected or modified to commit and push to GitHub.", stage="committing")

    files_to_commit: dict[str, str] = {}
    chosen_paths: dict[str, str] = {}

    for it in chosen:
        etype = it["entity_type"]
        rec = it["record"]
        gs = it.get("git_sync")
        # Reuse existing file path when pushing back to the same GitHub profile & subdirectory unless renamed
        reuse_path = ""
        if isinstance(gs, dict) and gs.get("github_profile_id") == github_profile_id and gs.get("path"):
            prev_base_name = str((gs.get("baseline") or {}).get("name") or "")
            rel_existing = _strip_base_path(str(gs["path"]), base_path)
            if prev_base_name == str(rec.get("name") or "") and rel_existing:
                reuse_path = str(gs["path"])
        repo_path = reuse_path or canonical_repo_path_for_entity(etype, rec, base_path=base_path)
        chosen_paths[it["key"]] = repo_path
        doc = serialize_entity_for_github(etype, rec, store)
        files_to_commit[repo_path] = json.dumps(doc, indent=2, sort_keys=False) + "\n"

    commit_message = generate_github_commit_message(chosen, base_path=base_path)
    return gh_prof, chosen, files_to_commit, chosen_paths, commit_message, base_path


def _finalize_redis_after_push(
    store: RedisStore,
    gh_prof: dict[str, Any],
    chosen: list[dict[str, Any]],
    chosen_paths: dict[str, str],
    push_res: dict[str, Any],
    commit_message: str,
    base_path: str,
) -> dict[str, Any]:
    github_profile_id = gh_prof["id"]
    commit_sha = str(push_res["commit_sha"])
    resolved_branch = str(push_res["branch"])
    subdir_created = str(push_res.get("subdirectory_created") or "")

    for it in chosen:
        etype = it["entity_type"]
        rec = it["record"]
        repo_path = chosen_paths[it["key"]]
        gs_clean = _build_git_sync_dict(
            gh_prof,
            resolved_branch,
            repo_path,
            commit_sha,
            etype,
            rec,
            timestamp_key="pushed_at",
        )
        if etype == "output":
            store.save_output(
                name=rec["name"],
                output_data=rec["output"],
                description=rec.get("description", ""),
                ui_meta=rec.get("ui_meta"),
                output_id=rec["id"],
                git_sync=gs_clean,
            )
        elif etype == "profile":
            store.save_profile(
                category=rec["category"],
                name=rec["name"],
                data=rec["data"],
                subtype=rec.get("subtype", ""),
                description=rec.get("description", ""),
                ui_meta=rec.get("ui_meta"),
                profile_id=rec["id"],
                git_sync=gs_clean,
            )
        elif etype == "deployment":
            store.save_deployment(
                name=rec["name"],
                use_case=rec["use_case"],
                declaration=rec["declaration"],
                ui_state=rec.get("ui_state"),
                description=rec.get("description", ""),
                deployment_id=rec["id"],
                git_sync=gs_clean,
            )
        elif etype == "composition":
            store.save_composition(
                name=rec["name"],
                output_id=rec.get("output_id", ""),
                deployment_id=rec.get("deployment_id", ""),
                description=rec.get("description", ""),
                dapi_url=rec.get("dapi_url", ""),
                config_uid=rec.get("config_uid", ""),
                license_id=str(rec.get("license_id") or ""),
                composition_id=rec["id"],
                git_sync=gs_clean,
            )

    if subdir_created and chosen:
        summary_txt = (
            f"Created subdirectory '{subdir_created}' and pushed {len(chosen)} object(s) to "
            f"{gh_prof['organization']}/{gh_prof['repository']}@{resolved_branch} (commit {commit_sha[:8]})"
        )
    elif subdir_created:
        summary_txt = (
            f"Created subdirectory '{subdir_created}' on "
            f"{gh_prof['organization']}/{gh_prof['repository']}@{resolved_branch} (commit {commit_sha[:8]})"
        )
    else:
        summary_txt = (
            f"Pushed {len(chosen)} object(s) to {gh_prof['organization']}/{gh_prof['repository']}@{resolved_branch} "
            f"(commit {commit_sha[:8]})"
        )
    store.update_github_profile_sync_meta(
        github_profile_id,
        last_push_at=utc_now_iso(),
        last_commit_sha=commit_sha,
        last_sync_summary=summary_txt,
        branch=resolved_branch,
    )
    return {
        "github_profile_id": github_profile_id,
        "repository": f"{gh_prof['organization']}/{gh_prof['repository']}",
        "branch": resolved_branch,
        "base_path": base_path,
        "subdirectory_created": subdir_created,
        "commit_sha": commit_sha,
        "commit_message": commit_message,
        "pushed_count": len(chosen),
        "files_committed": push_res["files_committed"],
        "summary": summary_txt,
    }


def push_redis_changes_to_github(
    store: RedisStore,
    github_profile_id: str,
    selected_keys: list[str] | None = None,
    include_all_local: bool = False,
) -> dict[str, Any]:
    """Serialize selected (or updated) Redis entities, auto-generate the commit message, push an atomic commit
    to GitHub, and clear ``git_sync.updated`` on all pushed Redis entries."""
    gh_prof, chosen, files_to_commit, chosen_paths, commit_message, base_path = _prepare_push_plan(
        store,
        github_profile_id,
        selected_keys=selected_keys,
        include_all_local=include_all_local,
    )
    client = GitHubRestClient(
        organization=gh_prof["organization"],
        repository=gh_prof["repository"],
        pat=gh_prof["pat"],
        api_base_url=gh_prof.get("api_base_url", "https://api.github.com"),
    )
    push_res = client.commit_and_push_files(
        branch=gh_prof.get("branch", "main"),
        files=files_to_commit,
        commit_message=commit_message,
        base_path=base_path,
    )
    return _finalize_redis_after_push(
        store,
        gh_prof,
        chosen,
        chosen_paths,
        push_res,
        commit_message,
        base_path,
    )


async def execute_push_stepwise_async(
    store: RedisStore,
    github_profile_id: str,
    selected_keys: list[str] | None = None,
    include_all_local: bool = False,
    on_stage: Callable[[str, str, str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the 4-stage GitHub Commit & Push workflow (Connecting -> Authentication -> Committing -> Pushing),
    reporting live step transitions and timestamped execution logs on the main asyncio loop."""

    def _ts() -> str:
        return datetime.now(timezone.utc).strftime("%H:%M:%S")

    def _emit_log(tag: str, text: str) -> None:
        if callable(on_log):
            on_log(f"[{_ts()}] [{tag}] {text}")

    def _emit_stage(stage_key: str, status: str, detail: str) -> None:
        if callable(on_stage):
            on_stage(stage_key, status, detail)

    active_stage = "connecting"
    try:
        gh_prof, chosen, files_to_commit, chosen_paths, commit_message, base_path = _prepare_push_plan(
            store,
            github_profile_id,
            selected_keys=selected_keys,
            include_all_local=include_all_local,
        )
        api_base = str(gh_prof.get("api_base_url") or "https://api.github.com").rstrip("/")
        repo_slug = f"{gh_prof['organization']}/{gh_prof['repository']}"
        target_branch = normalize_git_branch(str(gh_prof.get("branch") or "main")) or "main"

        client = GitHubRestClient(
            organization=gh_prof["organization"],
            repository=gh_prof["repository"],
            pat=gh_prof["pat"],
            api_base_url=api_base,
        )

        # Stage 1: Connecting
        active_stage = "connecting"
        _emit_stage("connecting", "running", f"Connecting to {api_base} ({repo_slug})...")
        _emit_log("CONNECT", f"Opening HTTPS connection to {api_base}/repos/{repo_slug}")
        await asyncio.sleep(0)
        conn_probe = await asyncio.to_thread(client.stage_connect)
        _emit_log(
            "CONNECT",
            f"Endpoint reachable — GET {conn_probe['target_url']} responded HTTP {conn_probe['status_code']}",
        )
        _emit_stage("connecting", "done", f"Connected to {api_base} (HTTP {conn_probe['status_code']})")

        # Stage 2: Authentication
        active_stage = "authentication"
        _emit_stage(
            "authentication",
            "running",
            f"Validating Personal Access Token and checking branch '{target_branch}'...",
        )
        _emit_log("AUTH", f"Verifying PAT permissions and resolving branch '{target_branch}' on {repo_slug}")
        await asyncio.sleep(0)
        auth_ctx = await asyncio.to_thread(
            client.stage_authenticate_and_inspect,
            conn_probe,
            target_branch,
            base_path,
        )
        resolved_branch = str(auth_ctx["branch"])
        if auth_ctx["repo_empty"]:
            auth_summary = f"Authenticated · empty repository — branch '{resolved_branch}' will be initialized"
            _emit_log("AUTH", f"PAT verified · repository has 0 commits; '{resolved_branch}' will be initialized")
        elif auth_ctx["branch_exists"]:
            head_short = str(auth_ctx["parent_sha"])[:8]
            auth_summary = f"Authenticated · branch '{resolved_branch}' verified (@ {head_short})"
            _emit_log("AUTH", f"PAT verified · branch '{resolved_branch}' HEAD={head_short}")
        else:
            auth_summary = f"Authenticated · new branch '{resolved_branch}' will be created"
            _emit_log("AUTH", f"PAT verified · branch '{resolved_branch}' will be created from base commit")
        if auth_ctx.get("subdirectory_created"):
            _emit_log(
                "AUTH",
                f"Subdirectory '{auth_ctx['subdirectory_created']}' does not exist yet — queued for creation",
            )
        _emit_stage("authentication", "done", auth_summary)

        # Stage 3: Committing
        active_stage = "committing"
        staged_count = len(files_to_commit) + (1 if auth_ctx.get("subdirectory_created") else 0)
        _emit_stage("committing", "running", f"Building Git tree and atomic commit ({staged_count} file(s))...")
        subject_line = commit_message.splitlines()[0] if commit_message else "Sync NGINX Declarative Studio"
        _emit_log("COMMIT", f"Commit message subject: {subject_line}")
        for f_path in sorted(files_to_commit.keys()):
            _emit_log("COMMIT", f"Staging {f_path} ({len(files_to_commit[f_path])} bytes)")
        if auth_ctx.get("subdirectory_created"):
            _emit_log("COMMIT", f"Staging {auth_ctx['subdirectory_created']}/.gitkeep (initialize subdirectory)")
        await asyncio.sleep(0)
        commit_ctx = await asyncio.to_thread(
            client.stage_create_commit,
            auth_ctx,
            files_to_commit,
            commit_message,
        )
        if commit_ctx["mode"] == "empty_repo_bootstrap":
            commit_done_txt = f"Prepared initial bootstrap commit ({len(commit_ctx['ordered_paths'])} file(s))"
            _emit_log("COMMIT", commit_done_txt)
        else:
            c_short = str(commit_ctx["commit_sha"])[:8]
            t_short = str(commit_ctx["tree_sha"])[:8]
            commit_done_txt = f"Created commit {c_short} (tree {t_short}, {len(commit_ctx['ordered_paths'])} file(s))"
            _emit_log("COMMIT", f"Created Git tree {t_short} and commit {c_short}")
        _emit_stage("committing", "done", commit_done_txt)

        # Stage 4: Pushing
        active_stage = "pushing"
        _emit_stage("pushing", "running", f"Pushing commit to refs/heads/{resolved_branch} on GitHub...")
        _emit_log("PUSH", f"Updating remote reference refs/heads/{resolved_branch} on {repo_slug}")
        await asyncio.sleep(0)
        push_res = await asyncio.to_thread(client.stage_push_reference, commit_ctx)
        final_res = _finalize_redis_after_push(
            store,
            gh_prof,
            chosen,
            chosen_paths,
            push_res,
            commit_message,
            base_path,
        )
        final_sha_short = str(final_res["commit_sha"])[:8]
        _emit_log("PUSH", f"Remote branch '{resolved_branch}' updated to {final_sha_short}")
        _emit_log("DONE", final_res["summary"])
        _emit_stage("pushing", "done", f"Pushed to {repo_slug}@{resolved_branch} ({final_sha_short})")
        return final_res

    except Exception as exc:
        err_stage = getattr(exc, "stage", "") or active_stage
        _emit_stage(err_stage, "error", str(exc))
        _emit_log("ERROR", str(exc))
        if isinstance(exc, GitHubSyncError):
            for ev_line in exc.format_evidence().splitlines():
                _emit_log("EVIDENCE", ev_line)
            raise
        raise GitHubSyncError(str(exc), stage=err_stage) from exc
