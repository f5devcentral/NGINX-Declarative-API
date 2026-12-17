"""FastAPI REST API router for the NGINX Declarative API v5.7 Web UI."""

from __future__ import annotations

from typing import Any, Literal, Optional

import httpx
import redis.exceptions
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from app.builder import (
    build_and_validate_output,
    build_api_gateway_declaration,
    build_reverse_proxy_declaration,
    build_stream_declaration,
    compose_full_declaration,
    fetch_sot_text,
    resolve_deployment_declaration,
    validate_reusable_profile,
)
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
    server_auth_profile: str = Field(default="", description="Optional Upstream/SoT authentication profile name for remote URLs")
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
    output_id: str = Field(..., description="Unique ID of the saved Output Profile")
    deployment_id: str = Field(..., description="Unique ID of the saved Deployment")
    dapi_url: Optional[str] = Field(default=None, description="Optional override URL for NGINX Declarative API")
    config_uid: Optional[str] = Field(default=None, description="Optional existing configUid to PATCH instead of POST")


class CompositionUpsert(BaseModel):
    id: Optional[str] = Field(default=None, description="Optional custom unique ID (defaults to UUID4)")
    name: str = Field(..., min_length=1, description="Display name of the saved Composer configuration")
    description: str = Field(default="", description="Optional notes")
    output_id: str = Field(..., min_length=1, description="Unique ID of the saved Output Profile")
    deployment_id: str = Field(..., min_length=1, description="Unique ID of the saved Deployment")
    dapi_url: str = Field(default="", description="Optional Declarative API target URL")
    config_uid: str = Field(default="", description="Optional existing configUid for PATCH updates")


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
    sauth = (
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
    deleted = _guard_redis(store.delete_output, output_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    return {"deleted": True, "id": output_id}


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
    deleted = _guard_redis(store.delete_profile, category, profile_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found in '{category}'.")
    return {"deleted": True, "category": category, "id": profile_id}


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
    deleted = _guard_redis(store.delete_deployment, deployment_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")
    return {"deleted": True, "id": deployment_id}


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


def _assemble_full_declaration(output_id: str, deployment_id: str, store: RedisStore) -> dict[str, Any]:
    out_rec = _guard_redis(store.get_output, output_id)
    if not out_rec:
        raise HTTPException(status_code=404, detail=f"Output profile '{output_id}' not found.")
    dep_rec = _guard_redis(store.get_deployment, deployment_id)
    if not dep_rec:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")

    try:
        output_dict = build_and_validate_output(out_rec["output"])
        decl_dict = _guard_redis(resolve_deployment_declaration, dep_rec, store)
        return compose_full_declaration(output_dict, decl_dict)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/declarations/full",
    summary="Retrieve a full-blown v5.7 declarative JSON (.output + .declaration) given output_id and deployment_id",
)
def get_full_declaration_query(
    output_id: str = Query(..., description="Unique ID of the saved Output Profile"),
    deployment_id: str = Query(..., description="Unique ID of the saved Deployment"),
    store: RedisStore = Depends(get_store),
) -> dict[str, Any]:
    return _assemble_full_declaration(output_id=output_id, deployment_id=deployment_id, store=store)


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
    full_json = _assemble_full_declaration(output_id=req.output_id, deployment_id=req.deployment_id, store=store)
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
    _assemble_full_declaration(output_id=body.output_id, deployment_id=body.deployment_id, store=store)
    return _guard_redis(
        store.save_composition,
        name=body.name,
        output_id=body.output_id,
        deployment_id=body.deployment_id,
        description=body.description,
        dapi_url=body.dapi_url,
        config_uid=body.config_uid,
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
    return _assemble_full_declaration(output_id=rec["output_id"], deployment_id=rec["deployment_id"], store=store)


@router.delete("/compositions/{composition_id}", summary="Delete a saved Composer record by unique ID")
def delete_composition(composition_id: str, store: RedisStore = Depends(get_store)) -> dict[str, Any]:
    deleted = _guard_redis(store.delete_composition, composition_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Composition '{composition_id}' not found.")
    return {"deleted": True, "id": composition_id}
