"""FastAPI REST API router for the NGINX Declarative API v5.7 Web UI."""

from __future__ import annotations

from typing import Any, Literal, Optional

import httpx
import redis.exceptions
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from app.builder import (
    build_and_validate_license,
    build_and_validate_output,
    build_api_gateway_declaration,
    build_reverse_proxy_declaration,
    build_stream_declaration,
    compose_full_declaration,
    fetch_sot_text,
    resolve_deployment_declaration,
    validate_reusable_profile,
)
from app.github_sync import (
    generate_github_commit_message,
    list_push_candidates_for_github_profile,
    pull_github_profile_to_redis,
    push_redis_changes_to_github,
    resync_entity_from_github,
    verify_github_profile_connection,
)
from app.license_inspector import inspect_nginx_license_jwt
from app.njs_checker import check_njs_source
from app.openapi_validator import validate_openapi_source
from app.schemas_v57 import Declaration, is_base64, validate_declaration_semantics
from app.store import PROFILE_CATEGORIES, RedisStore, resolve_output_submission_timeout


def get_store(request: Request) -> RedisStore:
    """FastAPI dependency returning the active ``RedisStore`` attached to ``app.state``."""
    store = getattr(request.app.state, "store", None)
    if store is None:
        store = RedisStore()
        request.app.state.store = store
    return store


def _guard_redis(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except redis.exceptions.RedisError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Redis backend is unreachable: {exc}",
        ) from exc


# ---------------------------------------------------------------------------
# Request Payload Schemas
# ---------------------------------------------------------------------------


class OutputProfileUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Display name of the output profile")
    description: str = Field(default="", description="Optional notes")
    output: dict[str, Any] = Field(..., description="Declarative .output object (nms or nginxone)")
    ui_meta: Optional[dict[str, Any]] = Field(
        default=None,
        description="Optional UI-internal metadata (such as submission timeout) excluded from .output",
    )


class ReusableProfileUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: Optional[str] = Field(default=None, description="Optional override display name (defaults to profile.name)")
    subtype: str = Field(default="", description="Optional subtype (e.g. client/server for auth, policy/log_profile for waf)")
    description: str = Field(default="", description="Optional description")
    data: dict[str, Any] = Field(..., description="v5.7 profile configuration object")
    ui_meta: dict[str, Any] = Field(default_factory=dict, description="Optional UI helper metadata")


class OpenAPIValidateRequest(BaseModel):
    source_type: Literal["inline", "url"] = "inline"
    content: str = Field(..., description="Raw YAML/JSON text, Base64 string, or HTTP(S) URL")
    fetch_remote: bool = Field(default=True, description="Fetch remote HTTP(S) URL during validation")


class NjsCheckRequest(BaseModel):
    source_type: Literal["inline", "url"] = "inline"
    content: str = Field(..., description="Raw JavaScript source code, Base64 string, or HTTP(S) URL")
    profile_name: str = Field(default="module", description="Module name used in diagnostic output")
    server_auth_profile: str = Field(
        default="",
        description="Optional Upstream/SoT authentication profile UUID (or name) for remote URLs",
    )
    disassemble: bool = Field(default=False, description="Pass '-d' to njs CLI to dump disassembled bytecode")
    expression: str = Field(default="", description="Optional JavaScript expression evaluated against default export 'mod'")


class DeploymentUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Deployment display name")
    description: str = Field(default="", description="Optional description")
    use_case: Literal["api_gateway", "reverse_proxy", "stream"]
    ui_state: Optional[dict[str, Any]] = Field(
        default=None,
        description="Structured use-case configuration state compiled with Redis profiles",
    )
    declaration: Optional[dict[str, Any]] = Field(
        default=None,
        description="Direct v5.7 .declaration JSON (used when ui_state is not provided)",
    )


class PublishToDapiRequest(BaseModel):
    output_id: str = Field(..., description="UUID of the saved Output Profile")
    deployment_id: str = Field(..., description="UUID of the saved Deployment")
    license_id: Optional[str] = Field(
        default=None,
        description="Optional NGINX License UUID from Redis to inject into .output.license",
    )
    license_name: Optional[str] = Field(
        default=None,
        description="Optional legacy NGINX License profile name fallback",
    )
    dapi_url: Optional[str] = Field(default=None, description="Optional override URL for NGINX Declarative API")
    config_uid: Optional[str] = Field(default=None, description="Optional existing configUid to PATCH instead of POST")


class LicenseUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Descriptive name of the NGINX License profile")
    description: str = Field(default="", description="Optional notes")
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="Declarative .output.license fields (endpoint, token, ssl_verify, grace_period, proxy, proxy_username, proxy_password)",
    )


class LicenseJwtInspectRequest(BaseModel):
    token: str = Field(default="", description="NGINX Plus JWT license token to decode and inspect")


class CompositionUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Display name of the saved Composer configuration")
    description: str = Field(default="", description="Optional notes")
    output_id: str = Field(..., min_length=1, description="UUID of the saved Output Profile")
    deployment_id: str = Field(..., min_length=1, description="UUID of the saved Deployment")
    license_id: str = Field(
        default="",
        description="Optional NGINX License UUID (referenced by UUID so raw JWT tokens never leave Redis)",
    )
    license_name: Optional[str] = Field(
        default=None,
        description="Optional legacy NGINX License profile name fallback (resolved to license_id UUID)",
    )
    dapi_url: str = Field(default="", description="Optional Declarative API target URL")
    config_uid: str = Field(default="", description="Optional existing configUid for PATCH updates")


class GitHubProfileUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Display name of the GitHub repository profile")
    description: str = Field(default="", description="Optional notes")
    enabled: bool = Field(default=True, description="Whether GitHub synchronization is enabled for this profile")
    organization: str = Field(default="", description="GitHub organization or owner name")
    repository: str = Field(default="", description="GitHub repository name")
    pat: str = Field(default="", description="GitHub Personal Access Token (PAT) with pull/commit/push access")
    branch: str = Field(default="main", description="Target Git branch (defaults to 'main')")
    base_path: str = Field(default="", description="Optional subdirectory path inside the GitHub repository")
    api_base_url: str = Field(default="https://api.github.com", description="GitHub REST API base URL")


class GitHubPushRequest(BaseModel):
    selected_keys: Optional[list[str]] = Field(
        default=None,
        description="Optional explicit entity keys (e.g. 'profile:rate_limit:<id>', 'output::<id>') to commit & push",
    )
    include_all_local: bool = Field(
        default=False,
        description="When true and selected_keys is omitted, pushes all local Redis entries to this GitHub repository",
    )


class GitHubResyncRequest(BaseModel):
    entity_type: Literal["output", "profile", "deployment", "composition"]
    id: str = Field(..., min_length=1, description="Unique ID of the local Redis entry to resync from GitHub")
    category: str = Field(default="", description="Profile category when entity_type is 'profile'")


# ---------------------------------------------------------------------------
# Router Definition
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/v1", tags=["NGINX Declarative API UI v2"])


@router.get("/status", summary="Retrieve Redis connectivity and entity summary")
def api_status(store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    return store.summary()


@router.post("/openapi/validate", summary="Import and validate an OpenAPI / Swagger specification (v5.7)")
def api_validate_openapi(req: OpenAPIValidateRequest) -> dict[str, Any]:
    return validate_openapi_source(
        source_type=req.source_type,
        content=req.content,
        fetch_remote=req.fetch_remote,
    )


def _resolve_njs_source_for_check(
    source_type: str,
    content: str,
    server_auth_profile: str,
    store: RedisStore,
) -> str:
    raw = (content or "").strip()
    if not raw:
        raise ValueError("JavaScript source content cannot be empty.")
    if source_type == "url" or raw.lower().startswith(("http://", "https://")):
        return fetch_sot_text(
            url=raw,
            store=store,
            server_auth_profile=server_auth_profile,
        )
    if is_base64(raw):
        import base64

        try:
            return base64.b64decode(raw).decode("utf-8")
        except Exception:
            return raw
    return content


@router.post("/njs/check", summary="Validate and debug NGINX JavaScript source using the standalone njs CLI")
def api_check_njs_source(
    req: NjsCheckRequest,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        js_code = _resolve_njs_source_for_check(
            source_type=req.source_type,
            content=req.content,
            server_auth_profile=req.server_auth_profile,
            store=store,
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return check_njs_source(
        code=js_code,
        profile_name=req.profile_name,
        disassemble=req.disassemble,
        expression=req.expression,
        njs_bin=store.settings.njs_bin,
    )


@router.post(
    "/profiles/njs/{profile_id}/check",
    summary="Check a saved NGINX JavaScript (njs) profile in Redis using the standalone njs CLI",
)
def api_check_saved_njs_profile(
    profile_id: str,
    disassemble: bool = Query(default=False, description="Include njs '-d' bytecode disassembly"),
    expression: str = Query(default="", description="Optional JS expression evaluated against default export 'mod'"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    rec = _guard_redis(store.get_profile, "njs", profile_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found in 'njs'.")
    file_d = (rec.get("data") or {}).get("file") or {}
    raw_content = str(file_d.get("content") or "")
    ui_meta = rec.get("ui_meta") or {}
    sauth = str(ui_meta.get("server_auth_id") or "").strip() or (
        file_d["authentication"][0].get("profile", "")
        if file_d.get("authentication")
        else ""
    )
    stype = "url" if raw_content.lower().startswith(("http://", "https://")) else "inline"
    try:
        js_code = _resolve_njs_source_for_check(stype, raw_content, sauth, store)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return check_njs_source(
        code=js_code,
        profile_name=str(rec.get("name") or "module"),
        disassemble=disassemble,
        expression=expression,
        njs_bin=store.settings.njs_bin,
    )


# ---------------- Output Profiles (.output) ----------------


@router.get("/outputs", summary="List all saved Output Profiles")
def list_output_profiles(store: RedisStore = Depends(get_store)) -> list[dict[str, Any]]:
    return _guard_redis(store.list_outputs)


@router.post("/outputs", status_code=201, summary="Create or save an Output Profile in Redis")
def create_output_profile(
    body: OutputProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        clean_output = build_and_validate_output(body.output)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _guard_redis(
        store.save_output,
        name=body.name,
        output_data=clean_output,
        description=body.description,
        ui_meta=body.ui_meta,
        output_id=body.id,
    )


@router.get("/outputs/{output_id}", summary="Get Output Profile metadata and configuration by unique ID")
def get_output_profile(output_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_output, output_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    return rec


@router.put("/outputs/{output_id}", summary="Update an existing Output Profile by unique ID")
def update_output_profile(
    output_id: str,
    body: OutputProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        clean_output = build_and_validate_output(body.output)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _guard_redis(
        store.save_output,
        name=body.name,
        output_data=clean_output,
        description=body.description,
        ui_meta=body.ui_meta,
        output_id=output_id,
    )


@router.delete("/outputs/{output_id}", summary="Delete an Output Profile by unique ID")
def delete_output_profile(output_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_output, output_id)
    if not rec or not _guard_redis(store.delete_output, rec["id"]):
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    return {"deleted": True, "id": rec["id"]}


@router.get(
    "/outputs/{output_id}/output",
    summary="Retrieve the declarative JSON for the Output Profile (.output section)",
)
@router.get(
    "/outputs/{output_id}/declaration",
    summary="Retrieve the declarative JSON for the Output Profile (.output section)",
)
@router.get(
    "/outputs/{output_id}/json",
    include_in_schema=False,
)
def get_output_profile_declarative_json(
    output_id: str,
    wrap: bool = Query(default=False, description="When true, wraps payload inside {'output': ...}"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    rec = _guard_redis(store.get_output, output_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    output_json = build_and_validate_output(rec["output"])
    return {"output": output_json} if wrap else output_json


# ---------------- NGINX Licenses (.output.license — Redis-Only) ----------------


@router.post("/licenses/inspect", summary="Decode an NGINX Plus JWT license token and inspect its expiration date")
def api_inspect_license_jwt(req: LicenseJwtInspectRequest) -> dict[str, Any]:
    return inspect_nginx_license_jwt(req.token)


@router.get("/licenses", summary="List all saved NGINX License profiles in Redis")
def list_licenses(store: RedisStore = Depends(get_store)) -> list[dict[str, Any]]:
    return _guard_redis(store.list_licenses)


@router.post("/licenses", status_code=201, summary="Create or save an NGINX License profile in local Redis")
def create_license_profile(
    body: LicenseUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        clean_data = build_and_validate_license(body.data, strict_jwt=True)
        return _guard_redis(
            store.save_license,
            name=body.name,
            data=clean_data,
            description=body.description,
            license_id=body.id,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/licenses/{license_id}", summary="Get NGINX License profile by unique ID")
def get_license_profile(license_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_license, license_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"NGINX License '{license_id}' not found.")
    return rec


@router.get(
    "/licenses/{license_id}/declaration",
    summary="Retrieve the declarative .output.license JSON for a saved NGINX License profile",
)
def get_license_declarative_json(
    license_id: str,
    wrap: bool = Query(default=False, description="When true, wraps payload inside {'license': ...}"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    rec = _guard_redis(store.get_license, license_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"NGINX License '{license_id}' not found.")
    lic_json = build_and_validate_license(rec.get("data") or {})
    return {"license": lic_json} if wrap else lic_json


@router.put("/licenses/{license_id}", summary="Update an existing NGINX License profile in Redis")
def update_license_profile(
    license_id: str,
    body: LicenseUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if not _guard_redis(store.get_license, license_id):
        raise HTTPException(status_code=404, detail=f"NGINX License '{license_id}' not found.")
    try:
        clean_data = build_and_validate_license(body.data, strict_jwt=True)
        return _guard_redis(
            store.save_license,
            name=body.name,
            data=clean_data,
            description=body.description,
            license_id=license_id,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/licenses/{license_id}", summary="Delete an NGINX License profile from Redis")
def delete_license_profile(license_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_license, license_id)
    if not rec or not _guard_redis(store.delete_license, rec["id"]):
        raise HTTPException(status_code=404, detail=f"NGINX License '{license_id}' not found.")
    return {"deleted": True, "id": rec["id"]}


# ---------------- Reusable Profiles ----------------


@router.get("/profiles", summary="List all reusable profiles across all categories")
def list_all_reusable_profiles(store: RedisStore = Depends(get_store)) -> dict[str, list[dict[str, Any]]]:
    return _guard_redis(store.list_all_profiles)


@router.get("/profiles/{category}", summary="List reusable profiles for a category")
def list_category_profiles(category: str, store: RedisStore = Depends(get_store)) -> list[dict[str, Any]]:
    if category not in PROFILE_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid profile category '{category}'. Supported: {list(PROFILE_CATEGORIES)}",
        )
    return _guard_redis(store.list_profiles, category)


@router.post("/profiles/{category}", status_code=201, summary="Create a reusable profile in Redis")
def create_category_profile(
    category: str,
    body: ReusableProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if category not in PROFILE_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid profile category '{category}'. Supported: {list(PROFILE_CATEGORIES)}",
        )
    try:
        prof_name, resolved_subtype, clean_data = validate_reusable_profile(category, body.subtype, body.data)
        saved = _guard_redis(
            store.save_profile,
            category=category,
            name=body.name or prof_name,
            data=clean_data,
            subtype=resolved_subtype,
            description=body.description,
            ui_meta=body.ui_meta,
            profile_id=body.id,
        )
        return saved
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/profiles/{category}/{profile_id}", summary="Retrieve a reusable profile by ID")
def get_category_profile(
    category: str,
    profile_id: str,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if category not in PROFILE_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category '{category}'.")
    rec = _guard_redis(store.get_profile, category, profile_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found in '{category}'.")
    return rec


@router.put("/profiles/{category}/{profile_id}", summary="Update a reusable profile by ID")
def update_category_profile(
    category: str,
    profile_id: str,
    body: ReusableProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if category not in PROFILE_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category '{category}'.")
    try:
        prof_name, resolved_subtype, clean_data = validate_reusable_profile(category, body.subtype, body.data)
        return _guard_redis(
            store.save_profile,
            category=category,
            name=body.name or prof_name,
            data=clean_data,
            subtype=resolved_subtype,
            description=body.description,
            ui_meta=body.ui_meta,
            profile_id=profile_id,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/profiles/{category}/{profile_id}", summary="Delete a reusable profile by ID")
def delete_category_profile(
    category: str,
    profile_id: str,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if category not in PROFILE_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category '{category}'.")
    rec = _guard_redis(store.get_profile, category, profile_id)
    if not rec or not _guard_redis(store.delete_profile, category, rec["id"]):
        raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found in '{category}'.")
    return {"deleted": True, "category": category, "id": rec["id"]}


# ---------------- Deployments & Declarative JSON Generation ----------------


def _compile_deployment_payload(body: DeploymentUpsert, store: RedisStore) -> dict[str, Any]:
    if body.ui_state is not None:
        if body.use_case == "api_gateway":
            return build_api_gateway_declaration(body.ui_state, store)
        if body.use_case == "stream":
            return build_stream_declaration(body.ui_state, store)
        return build_reverse_proxy_declaration(body.ui_state, store)
    if body.declaration is not None:
        sem_errors = validate_declaration_semantics(body.declaration)
        if sem_errors:
            raise ValueError("Declaration validation errors: " + "; ".join(sem_errors))
        validated = Declaration.model_validate(body.declaration)
        return validated.model_dump(exclude_none=True)
    raise ValueError("Either 'ui_state' or 'declaration' must be supplied.")


@router.get("/deployments", summary="List saved Deployments")
def list_deployments(
    use_case: Optional[Literal["api_gateway", "reverse_proxy", "stream"]] = Query(default=None),
    store: RedisStore = Depends(get_store),
) -> list[dict[str, Any]]:
    return _guard_redis(store.list_deployments, use_case=use_case)


@router.post("/deployments", status_code=201, summary="Compile, validate, and persist a Deployment in Redis")
def create_deployment(
    body: DeploymentUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        compiled = _guard_redis(_compile_deployment_payload, body, store)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _guard_redis(
        store.save_deployment,
        name=body.name,
        use_case=body.use_case,
        declaration=compiled,
        ui_state=body.ui_state or {},
        description=body.description,
        deployment_id=body.id,
    )


@router.get("/deployments/{deployment_id}", summary="Retrieve a Deployment record by unique ID")
def get_deployment(deployment_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_deployment, deployment_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")
    return rec


@router.put("/deployments/{deployment_id}", summary="Update an existing Deployment in Redis")
def update_deployment(
    deployment_id: str,
    body: DeploymentUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        compiled = _guard_redis(_compile_deployment_payload, body, store)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _guard_redis(
        store.save_deployment,
        name=body.name,
        use_case=body.use_case,
        declaration=compiled,
        ui_state=body.ui_state or {},
        description=body.description,
        deployment_id=deployment_id,
    )


@router.delete("/deployments/{deployment_id}", summary="Delete a Deployment by unique ID")
def delete_deployment(deployment_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_deployment, deployment_id)
    if not rec or not _guard_redis(store.delete_deployment, rec["id"]):
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")
    return {"deleted": True, "id": rec["id"]}


@router.get(
    "/deployments/{deployment_id}/declaration",
    summary="Retrieve the declarative JSON of a Deployment (.declaration section)",
)
def get_deployment_declaration_json(
    deployment_id: str,
    wrap: bool = Query(default=False, description="When true, wraps payload inside {'declaration': ...}"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    rec = _guard_redis(store.get_deployment, deployment_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")
    try:
        decl_json = _guard_redis(resolve_deployment_declaration, rec, store)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"declaration": decl_json} if wrap else decl_json


def _assemble_full_declaration(
    output_id: str,
    deployment_id: str,
    store: RedisStore,
    license_id: str = "",
    license_name: str = "",
) -> dict[str, Any]:
    out_rec = _guard_redis(store.get_output, output_id)
    if not out_rec:
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    dep_rec = _guard_redis(store.get_deployment, deployment_id)
    if not dep_rec:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")

    lic_data: dict[str, Any] | None = None
    clean_lic_id = (license_id or "").strip()
    clean_lic_name = (license_name or "").strip()
    if clean_lic_id:
        lic_rec = _guard_redis(store.resolve_license, clean_lic_id)
        if not lic_rec:
            raise HTTPException(
                status_code=422,
                detail=f"NGINX License '{clean_lic_id}' not found in Redis.",
            )
        lic_data = lic_rec.get("data") or {}
    elif clean_lic_name:
        lic_rec = _guard_redis(store.resolve_license, clean_lic_name)
        if not lic_rec:
            raise HTTPException(
                status_code=422,
                detail=f"NGINX License '{clean_lic_name}' not found in Redis.",
            )
        lic_data = lic_rec.get("data") or {}

    try:
        output_dict = build_and_validate_output(out_rec["output"])
        decl_dict = _guard_redis(resolve_deployment_declaration, dep_rec, store)
        return compose_full_declaration(output_dict, decl_dict, license_dict=lic_data)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/declarations/full",
    summary="Retrieve a full-blown v5.7 declarative JSON (.output + .declaration) given output_id, deployment_id, and optional license_id",
)
def get_full_declaration_query(
    output_id: str = Query(..., description="UUID of the saved Output Profile"),
    deployment_id: str = Query(..., description="UUID of the saved Deployment"),
    license_id: str = Query(default="", description="Optional NGINX License UUID from Redis"),
    license_name: str = Query(default="", description="Optional legacy NGINX License profile name fallback"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    return _assemble_full_declaration(
        output_id=output_id,
        deployment_id=deployment_id,
        store=store,
        license_id=license_id,
        license_name=license_name,
    )


@router.get(
    "/deployments/{deployment_id}/full/{output_id}",
    summary="Retrieve a full-blown v5.7 declarative JSON (.output + .declaration) by path IDs",
)
def get_full_declaration_path(
    deployment_id: str,
    output_id: str,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    return _assemble_full_declaration(output_id=output_id, deployment_id=deployment_id, store=store)


@router.post(
    "/declarations/publish",
    summary="Generate and submit a full v5.7 declaration directly to NGINX Declarative API (/v5.7/config)",
)
def publish_full_declaration_to_dapi(
    req: PublishToDapiRequest,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    full_json = _assemble_full_declaration(
        output_id=req.output_id,
        deployment_id=req.deployment_id,
        store=store,
        license_id=req.license_id or "",
        license_name=req.license_name or "",
    )
    out_rec = _guard_redis(store.get_output, req.output_id)
    timeout_s = resolve_output_submission_timeout(out_rec)
    base_url = (req.dapi_url or store.settings.dapi_base_url).rstrip("/")
    target_url = (
        f"{base_url}/v5.7/config/{req.config_uid.strip()}"
        if req.config_uid and req.config_uid.strip()
        else f"{base_url}/v5.7/config"
    )
    method = "PATCH" if (req.config_uid and req.config_uid.strip()) else "POST"

    try:
        resp = httpx.request(method, target_url, json=full_json, timeout=timeout_s)
        try:
            resp_body: Any = resp.json()
        except Exception:
            resp_body = resp.text
        return {
            "submitted": resp.status_code < 400,
            "target_url": target_url,
            "method": method,
            "status_code": resp.status_code,
            "response": resp_body,
        }
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail=f"Submission to NGINX Declarative API at {target_url} timed out after {int(timeout_s)}s: {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach NGINX Declarative API at {target_url}: {exc}",
        ) from exc


# ---------------- Saved Composers ----------------


@router.get("/compositions", summary="List all saved Composer configurations")
def list_compositions(store: RedisStore = Depends(get_store)) -> list[dict[str, Any]]:
    return _guard_redis(store.list_compositions)


@router.post("/compositions", status_code=201, summary="Create or save a Composer configuration in Redis")
def create_composition(
    body: CompositionUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    _assemble_full_declaration(
        output_id=body.output_id,
        deployment_id=body.deployment_id,
        store=store,
        license_id=body.license_id,
        license_name=body.license_name or "",
    )
    return _guard_redis(
        store.save_composition,
        name=body.name,
        output_id=body.output_id,
        deployment_id=body.deployment_id,
        description=body.description,
        dapi_url=body.dapi_url,
        config_uid=body.config_uid,
        license_id=body.license_id if body.license_id else (None if body.license_name else ""),
        license_name=body.license_name,
        composition_id=body.id,
    )


@router.get("/compositions/{composition_id}", summary="Retrieve a saved Composer record by unique ID")
def get_composition(composition_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_composition, composition_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Composition '{composition_id}' not found.")
    return rec


@router.get(
    "/compositions/{composition_id}/declaration",
    summary="Assemble and retrieve the full v5.7 declarative JSON for a saved Composer",
)
def get_composition_full_declaration(composition_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_composition, composition_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Composition '{composition_id}' not found.")
    return _assemble_full_declaration(
        output_id=rec["output_id"],
        deployment_id=rec["deployment_id"],
        store=store,
        license_id=str(rec.get("license_id") or ""),
        license_name=str(rec.get("license_name") or ""),
    )


@router.delete("/compositions/{composition_id}", summary="Delete a saved Composer record by unique ID")
def delete_composition(composition_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_composition, composition_id)
    if not rec or not _guard_redis(store.delete_composition, rec["id"]):
        raise HTTPException(status_code=404, detail=f"Composition '{composition_id}' not found.")
    return {"deleted": True, "id": rec["id"]}


@router.put("/compositions/{composition_id}", summary="Update an existing Composer configuration in Redis")
def update_composition(
    composition_id: str,
    body: CompositionUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    existing = _guard_redis(store.get_composition, composition_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Composition '{composition_id}' not found.")
    _assemble_full_declaration(
        output_id=body.output_id,
        deployment_id=body.deployment_id,
        store=store,
        license_id=body.license_id,
        license_name=body.license_name or "",
    )
    return _guard_redis(
        store.save_composition,
        name=body.name,
        output_id=body.output_id,
        deployment_id=body.deployment_id,
        description=body.description,
        dapi_url=body.dapi_url,
        config_uid=body.config_uid,
        license_id=body.license_id if body.license_id else (None if body.license_name else ""),
        license_name=body.license_name,
        composition_id=existing["id"],
    )


# ---------------- Source of Truth: GitHub Profiles & Sync ----------------


@router.get("/github/profiles", summary="List all configured GitHub Source-of-Truth profiles")
def list_github_profiles(store: RedisStore = Depends(get_store)) -> list[dict[str, Any]]:
    return _guard_redis(store.list_github_profiles, mask_secrets=True)


@router.post("/github/profiles", status_code=201, summary="Create a GitHub Source-of-Truth profile in Redis")
def create_github_profile(
    body: GitHubProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        return _guard_redis(
            store.save_github_profile,
            name=body.name,
            organization=body.organization,
            repository=body.repository,
            pat=body.pat,
            branch=body.branch,
            base_path=body.base_path,
            enabled=body.enabled,
            description=body.description,
            api_base_url=body.api_base_url,
            profile_id=body.id,
            mask_secrets=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/github/profiles/{profile_id}", summary="Inspect a GitHub Source-of-Truth profile by unique ID")
def get_github_profile(profile_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_github_profile, profile_id, mask_secrets=True)
    if not rec:
        raise HTTPException(status_code=404, detail=f"GitHub profile '{profile_id}' not found.")
    return rec


@router.put("/github/profiles/{profile_id}", summary="Update an existing GitHub Source-of-Truth profile")
def update_github_profile(
    profile_id: str,
    body: GitHubProfileUpsert,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    if not _guard_redis(store.get_github_profile, profile_id, mask_secrets=True):
        raise HTTPException(status_code=404, detail=f"GitHub profile '{profile_id}' not found.")
    try:
        return _guard_redis(
            store.save_github_profile,
            name=body.name,
            organization=body.organization,
            repository=body.repository,
            pat=body.pat,
            branch=body.branch,
            base_path=body.base_path,
            enabled=body.enabled,
            description=body.description,
            api_base_url=body.api_base_url,
            profile_id=profile_id,
            mask_secrets=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/github/profiles/{profile_id}", summary="Delete a GitHub Source-of-Truth profile by unique ID")
def delete_github_profile(profile_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    rec = _guard_redis(store.get_github_profile, profile_id, mask_secrets=True)
    if not rec or not _guard_redis(store.delete_github_profile, rec["id"]):
        raise HTTPException(status_code=404, detail=f"GitHub profile '{profile_id}' not found.")
    return {"deleted": True, "id": rec["id"]}


@router.post("/github/profiles/{profile_id}/verify", summary="Verify repository reachability and PAT credentials")
def api_verify_github_profile(profile_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    try:
        return _guard_redis(verify_github_profile_connection, store, profile_id)
    except ValueError as exc:
        code = 404 if "not found" in str(exc).lower() else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post(
    "/github/profiles/{profile_id}/pull",
    summary="Pull Output Profiles, Profiles, Deployments, and Full Composers from GitHub into Redis",
)
def api_pull_github_profile(profile_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    try:
        return _guard_redis(pull_github_profile_to_redis, store, profile_id)
    except ValueError as exc:
        code = 404 if "not found" in str(exc).lower() else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.get(
    "/github/profiles/{profile_id}/changes",
    summary="List updated entries and preview auto-generated Git commit message for a GitHub profile",
)
def api_list_github_profile_changes(profile_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    gh_prof = _guard_redis(store.get_github_profile, profile_id, mask_secrets=True)
    if not gh_prof:
        raise HTTPException(status_code=404, detail=f"GitHub profile '{profile_id}' not found.")
    candidates = _guard_redis(list_push_candidates_for_github_profile, store, gh_prof["id"])

    def _slim(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "key": it["key"],
                "entity_type": it["entity_type"],
                "category": it["category"],
                "use_case": it["use_case"],
                "id": it["id"],
                "name": it["name"],
                "group_label": it["group_label"],
                "git_sync": {
                    k: v for k, v in (it.get("git_sync") or {}).items() if k != "baseline"
                }
                if isinstance(it.get("git_sync"), dict)
                else None,
            }
            for it in items
        ]

    return {
        "github_profile_id": gh_prof["id"],
        "updated": _slim(candidates["updated"]),
        "other_local": _slim(candidates["other_local"]),
        "commit_message": generate_github_commit_message(
            candidates["updated"],
            base_path=str(gh_prof.get("base_path") or ""),
        ),
    }


@router.post(
    "/github/profiles/{profile_id}/push",
    summary="Commit and push modified/selected Redis objects back to GitHub with an auto-generated commit message",
)
def api_push_github_profile(
    profile_id: str,
    body: Optional[GitHubPushRequest] = None,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    req = body or GitHubPushRequest()
    try:
        return _guard_redis(
            push_redis_changes_to_github,
            store,
            profile_id,
            selected_keys=req.selected_keys,
            include_all_local=req.include_all_local,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc).lower() else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post(
    "/github/resync",
    summary="Discard local Redis edits on an entry and restore its authoritative version from GitHub",
)
def api_resync_entity(
    body: GitHubResyncRequest,
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    try:
        return _guard_redis(
            resync_entity_from_github,
            store,
            entity_type=body.entity_type,
            entity_id=body.id,
            category=body.category,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc).lower() else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc
