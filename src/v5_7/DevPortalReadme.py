import json
import re
import time
from typing import Any
from urllib.parse import quote
from typing import Tuple, Any

import requests

# NGINX Declarative API modules
from NcgConfig import NcgConfig
from AppLogger import get_logger

# pydantic models
from V5_7_NginxConfigDeclaration import *


DEFAULT_README_API_BASE_URL = "https://api.readme.com/v2"


def _get_readme_api_base_url() -> str:
    return (
        NcgConfig.config.get("devportal", {})
        .get("readme", {})
        .get("api_base_url", DEFAULT_README_API_BASE_URL)
        .rstrip("/")
    )

# Official SemVer 2.0.0 regular expression (https://semver.org/)
SEMVER_REGEX = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)


class ReadMeAPIError(Exception):
    """Raised when `raise_on_error=True` and validation or a ReadMe API call fails."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        detail: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


def validate_semver(
    version: str, source_label: str
) -> tuple[bool, str | None, str | None]:
    """
    Validate that `version` conforms strictly to Semantic Versioning 2.0.0.
    Returns `(is_valid, error_title, error_detail)`.
    """
    candidate = version.strip()
    if SEMVER_REGEX.match(candidate):
        return True, None, None

    hints: list[str] = []
    if candidate.lower().startswith("v") and SEMVER_REGEX.match(candidate[1:]):
        hints.append(
            f"Remove the leading 'v' (use '{candidate[1:]}' instead of '{candidate}')."
        )
    elif re.match(r"^\d+\.\d+$", candidate):
        hints.append(
            f"All three MAJOR.MINOR.PATCH numbers are required (e.g. '{candidate}.0')."
        )

    base_detail = (
        "Version must follow Semantic Versioning 2.0.0: "
        "MAJOR.MINOR.PATCH[-prerelease][+build] (e.g. '1.0.0' or '2.1.0-beta.1')."
    )
    if hints:
        base_detail = f"{base_detail} {' '.join(hints)}"

    return (
        False,
        f"Invalid SemVer version '{version}' in {source_label}",
        base_detail,
    )


def publish_openapi_to_readme(
    openapi_schema: str,
    api_key: str,
    *,
    branch: str | None = None,
    unique_id: str | None = None,
    set_as_default: bool = False,
    rename_default_version: bool = False,
    wait_for_completion: bool = True,
    poll_interval: float = 2.0,
    timeout: float = 120.0,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """
    Create or update REST API documentation in ReadMe from OpenAPI schema text,
    enforcing SemVer 2.0.0 versioning and returning a structured `dict`.

    Args:
        openapi_schema: OpenAPI 3.x / Swagger 2.0 specification as JSON or YAML text (`str`).
        api_key: ReadMe API key (`rdme_...`).
        branch: Optional SemVer version override (e.g. `"2.0.0"`). When omitted,
            defaults to `info.version` inside `openapi_schema`.
        unique_id: Unique identifier used by ReadMe to track/update this OpenAPI spec
            (e.g. `"users-api"` or `"users-api.json"`). Defaults to `"openapi.json"`
            or `"openapi.yaml"`.
        set_as_default: Mark this version as the default (`release_stage="default"`)
            so it is served at the root `/reference` path without a `/vX.Y.Z` prefix.
        rename_default_version: Rename the existing default version (e.g. `"1.0"`)
            in-place instead of creating an additional version alongside it.
        wait_for_completion: Poll ReadMe until async doc generation finishes.
        poll_interval: Seconds between status checks while queued.
        timeout: Max seconds to wait for ReadMe processing to complete.
        raise_on_error: Raise `ReadMeAPIError` instead of returning an error `dict`.
    """
    logger = get_logger()

    # 1. If an explicit `branch` override was provided, validate SemVer upfront
    if branch is not None:
        if not isinstance(branch, str):
            return _fail(
                error="Invalid `branch` parameter",
                detail="Expected `branch` to be a string.",
                status_code=400,
                branch=None,
                raise_on_error=raise_on_error,
            )
        is_valid, err_title, err_detail = validate_semver(branch, "`branch` parameter")
        if not is_valid:
            return _fail(
                error=err_title or "Invalid SemVer branch",
                detail=err_detail,
                status_code=400,
                branch=branch,
                raise_on_error=raise_on_error,
            )

    # 2. Validate OpenAPI text input and extract `info.version` if `branch` was omitted
    try:
        readme_filename, multipart_base, schema_version = _prepare_multipart_payload(
            openapi_schema,
            unique_id,
            need_schema_version=(branch is None),
        )
    except (TypeError, ValueError) as exc:
        return _fail(
            error="Invalid OpenAPI schema input",
            detail=str(exc),
            status_code=400,
            branch=branch,
            raise_on_error=raise_on_error,
        )

    if branch is not None:
        target_branch = branch.strip()
    else:
        if not schema_version:
            return _fail(
                error="Missing OpenAPI `info.version`",
                detail=(
                    "No `branch` override was provided and `info.version` could not "
                    "be found in the OpenAPI schema."
                ),
                status_code=400,
                branch=None,
                raise_on_error=raise_on_error,
            )
        is_valid, err_title, err_detail = validate_semver(
            schema_version, "OpenAPI `info.version`"
        )
        if not is_valid:
            return _fail(
                error=err_title or "Invalid SemVer in OpenAPI `info.version`",
                detail=err_detail,
                status_code=400,
                branch=schema_version,
                raise_on_error=raise_on_error,
            )
        target_branch = schema_version.strip()

    # 3. Validate explicit `api_key` argument
    resolved_key = api_key.strip() if isinstance(api_key, str) else ""
    if not resolved_key:
        return _fail(
            error="Missing ReadMe API key",
            detail="Provide a non-empty api_key",
            status_code=401,
            branch=target_branch,
            raise_on_error=raise_on_error,
        )

    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Accept": "application/json",
    }

    readme_api_base_url = _get_readme_api_base_url()
    encoded_branch = quote(target_branch, safe="")
    encoded_id = quote(readme_filename, safe="")
    collection_url = f"{readme_api_base_url}/branches/{encoded_branch}/apis"
    item_url = f"{collection_url}/{encoded_id}"

    try:
        with requests.Session() as session:
            session.headers.update(headers)

            # 4. Ensure the target SemVer version/branch exists in ReadMe
            branch_err = _ensure_branch_exists(
                session=session,
                target_branch=target_branch,
                encoded_branch=encoded_branch,
                set_as_default=set_as_default,
                rename_default_version=rename_default_version,
                raise_on_error=raise_on_error,
            )
            if branch_err is not None:
                return branch_err

            # 5. Check if this API definition already exists on the branch
            logger.debug(f"GET {item_url} {session.headers}")
            check_resp = session.get(item_url, timeout=30)
            if check_resp.status_code not in (200, 404):
                return _handle_http_error(
                    check_resp,
                    "checking existing API definition",
                    target_branch,
                    raise_on_error,
                )
            exists = check_resp.status_code == 200

            # 6. Create (POST) or Update (PUT) the OpenAPI definition
            if exists:
                logger.debug(f"PUT {item_url} {session.headers} {multipart_base}")
                upload_resp = session.put(item_url, files=multipart_base, timeout=60)
            else:
                post_files = {**multipart_base, "filename": (None, readme_filename)}
                logger.debug(f"POST {collection_url} {session.headers} {multipart_base}")
                upload_resp = session.post(collection_url, files=post_files, timeout=60)
                if upload_resp.status_code == 409:
                    logger.debug(f"PUT {item_url} {session.headers} {multipart_base}")
                    upload_resp = session.put(item_url, files=multipart_base, timeout=60)

            if not upload_resp.ok:
                return _handle_http_error(
                    upload_resp,
                    "uploading OpenAPI specification",
                    target_branch,
                    raise_on_error,
                )

            result_data = _extract_data(upload_resp.json())
            last_status_code = upload_resp.status_code

            # 7. Poll async processing status until "done" or failed
            if wait_for_completion:
                resource_uri = result_data.get("uri")
                poll_url = (
                    f"{readme_api_base_url}{resource_uri}"
                    if resource_uri and resource_uri.startswith("/")
                    else item_url
                )

                deadline = time.monotonic() + timeout
                while True:
                    upload_info = result_data.get("upload") or {}
                    status = upload_info.get("status")

                    if status == "done":
                        break

                    if status in {"failed", "failed_update"}:
                        reason = upload_info.get(
                            "reason", "Unknown OpenAPI validation error."
                        )
                        return _fail(
                            error=f"ReadMe failed to generate docs ({status})",
                            detail=reason,
                            status_code=422,
                            branch=target_branch,
                            raise_on_error=raise_on_error,
                        )

                    if time.monotonic() >= deadline:
                        return _fail(
                            error="Timed out waiting for ReadMe processing",
                            detail=f"Exceeded {timeout}s timeout (last status: {status!r}).",
                            status_code=None,
                            branch=target_branch,
                            raise_on_error=raise_on_error,
                        )

                    time.sleep(poll_interval)
                    logger.debug(f"GET {poll_url}")
                    poll_resp = session.get(poll_url, timeout=30)
                    if not poll_resp.ok:
                        return _handle_http_error(
                            poll_resp,
                            "polling OpenAPI upload status",
                            target_branch,
                            raise_on_error,
                        )
                    last_status_code = poll_resp.status_code
                    result_data = _extract_data(poll_resp.json())

            # 8. Resolve public-facing Developer Portal URLs
            reference_url, page_urls = _resolve_portal_urls(
                session=session,
                encoded_branch=encoded_branch,
                api_data=result_data,
                fetch_pages=wait_for_completion,
            )
            portal_url = page_urls[0] if page_urls else reference_url

            return {
                "ok": True,
                "status_code": last_status_code,
                "branch": target_branch,
                "portal_url": portal_url,
                "reference_url": reference_url,
                "page_urls": page_urls,
                "uri": result_data.get("uri"),
                "data": result_data,
            }

    except requests.RequestException as exc:
        return _fail(
            error="Network error communicating with ReadMe API",
            detail=str(exc),
            status_code=None,
            branch=target_branch,
            raise_on_error=raise_on_error,
        )


def _ensure_branch_exists(
    *,
    session: requests.Session,
    target_branch: str,
    encoded_branch: str,
    set_as_default: bool,
    rename_default_version: bool,
    raise_on_error: bool,
) -> dict[str, Any] | None:
    """
    Ensure `target_branch` exists in ReadMe.
    Returns `None` on success, or an error payload dict on failure.
    """
    logger = get_logger()

    readme_api_base_url = _get_readme_api_base_url()
    branch_url = f"{readme_api_base_url}/branches/{encoded_branch}"
    logger.debug(f"GET {branch_url}")
    get_resp = session.get(branch_url, timeout=30)

    if get_resp.status_code == 200:
        if set_as_default:
            branch_data = get_resp.json().get("data", {})
            if branch_data.get("release_stage") != "default":
                logger.debug(f"PATCH {branch_url} {session.headers} {json.dumps({"release_stage": "default"})}")
                patch_resp = session.patch(
                    branch_url,
                    json={"release_stage": "default"},
                    timeout=30,
                )
                if not patch_resp.ok:
                    return _handle_http_error(
                        patch_resp,
                        f"setting branch '{target_branch}' as default",
                        target_branch,
                        raise_on_error,
                    )
        return None

    if get_resp.status_code != 404:
        return _handle_http_error(
            get_resp,
            f"checking version branch '{target_branch}'",
            target_branch,
            raise_on_error,
        )

    stable_url = f"{readme_api_base_url}/branches/stable"
    if rename_default_version:
        logger.debug(f"PATCH {stable_url} {session.headers} {json.dumps({"name": target_branch})}")
        patch_resp = session.patch(
            stable_url,
            json={"name": target_branch},
            timeout=30,
        )
        if not patch_resp.ok:
            return _handle_http_error(
                patch_resp,
                f"renaming default version to '{target_branch}'",
                target_branch,
                raise_on_error,
            )
        return None

    logger.debug(f"GET {stable_url}")
    stable_resp = session.get(stable_url, timeout=30)
    if not stable_resp.ok:
        return _handle_http_error(
            stable_resp,
            "fetching base 'stable' version",
            target_branch,
            raise_on_error,
        )
    stable_name = stable_resp.json().get("data", {}).get("name", "stable")

    create_payload: dict[str, Any] = {
        "name": target_branch,
        "forked_from": stable_name,
    }
    if set_as_default:
        create_payload["release_stage"] = "default"

    logger.debug(f"POST {readme_api_base_url}/branches {session.headers} {create_payload}")
    create_resp = session.post(
        f"{readme_api_base_url}/branches",
        json=create_payload,
        timeout=30,
    )
    if create_resp.ok:
        return None

    # Fallback for ReadMe Free ("Starter") plan (1-version limit): rename default in-place
    if create_resp.status_code in (400, 402, 403):
        logger.debug(f"PATCH {stable_url} {session.headers} {json.dumps({"name": target_branch})}")
        patch_resp = session.patch(
            stable_url,
            json={"name": target_branch},
            timeout=30,
        )
        if patch_resp.ok:
            return None

    return _handle_http_error(
        create_resp,
        f"creating version branch '{target_branch}'",
        target_branch,
        raise_on_error,
    )


def _resolve_portal_urls(
    session: requests.Session,
    encoded_branch: str,
    api_data: dict[str, Any],
    fetch_pages: bool = True,
) -> tuple[str | None, list[str]]:
    """Build the public ReadMe portal base reference URL and endpoint page URLs."""
    logger = get_logger()

    readme_api_base_url = _get_readme_api_base_url()
    logger.debug(f"GET {readme_api_base_url}/projects/me")
    proj_resp = session.get(f"{readme_api_base_url}/projects/me", timeout=30)
    if not proj_resp.ok:
        return None, []
    proj_data = proj_resp.json().get("data", {})
    base_url = proj_data.get("base_url") or (
        f"https://{proj_data['subdomain']}.readme.io"
        if proj_data.get("subdomain")
        else None
    )
    if not base_url:
        return None, []
    base_url = base_url.rstrip("/")

    logger.debug(f"GET {readme_api_base_url}/branches/{encoded_branch}")
    branch_resp = session.get(
        f"{readme_api_base_url}/branches/{encoded_branch}", timeout=30
    )
    version_prefix = ""
    if branch_resp.ok:
        branch_data = branch_resp.json().get("data", {})
        if branch_data.get("release_stage") != "default":
            version_name = branch_data.get("name")
            if version_name:
                version_prefix = f"/v{version_name}"

    reference_url = f"{base_url}{version_prefix}/reference"
    if not fetch_pages:
        return reference_url, []

    schema = api_data.get("schema") if isinstance(api_data.get("schema"), dict) else {}
    api_title = (schema.get("info") or {}).get("title", "")
    expected_slugs = _expected_schema_slugs(schema)

    logger.debug(f"GET {readme_api_base_url}/branches/{encoded_branch}/categories/reference")
    cats_resp = session.get(
        f"{readme_api_base_url}/branches/{encoded_branch}/categories/reference",
        timeout=30,
    )
    slugs: list[str] = []
    if cats_resp.ok:
        categories = cats_resp.json().get("data", [])
        target_cats = (
            [c for c in categories if c.get("title", "").lower() == api_title.lower()]
            if api_title
            else []
        )

        for candidate_group in (target_cats, categories):
            if not candidate_group:
                continue
            group_slugs: list[str] = []
            for cat in candidate_group:
                cat_uri = cat.get("uri")
                if not cat_uri:
                    continue
                safe_uri = quote(cat_uri, safe="/%")
                logger.debug(f"GET {readme_api_base_url}{safe_uri}/pages")
                pages_resp = session.get(
                    f"{readme_api_base_url}{safe_uri}/pages", timeout=30
                )
                if pages_resp.ok:
                    group_slugs.extend(_collect_slugs(pages_resp.json().get("data", [])))

            if candidate_group is not target_cats and expected_slugs:
                filtered = [s for s in group_slugs if s in expected_slugs]
                if filtered:
                    group_slugs = filtered

            if group_slugs:
                slugs = group_slugs
                break

    if not slugs and expected_slugs:
        slugs = expected_slugs

    seen: set[str] = set()
    page_urls: list[str] = []
    for slug in slugs:
        if slug not in seen:
            seen.add(slug)
            page_urls.append(f"{reference_url}/{slug}")

    return reference_url, page_urls


def _collect_slugs(items: Any) -> list[str]:
    if isinstance(items, dict):
        items = items.get("pages") or items.get("children") or [items]
    if not isinstance(items, list):
        return []

    slugs: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue

        nested_items: list[Any] = []
        for key in ("pages", "children", "subpages"):
            val = item.get(key)
            if isinstance(val, list) and val:
                nested_items.extend(val)

        if nested_items:
            if item.get("type") == "endpoint" and _extract_item_slug(item):
                slugs.append(_extract_item_slug(item))  # type: ignore[arg-type]
            slugs.extend(_collect_slugs(nested_items))
        else:
            slug = _extract_item_slug(item)
            if slug:
                slugs.append(slug)

    return slugs


def _extract_item_slug(item: dict[str, Any]) -> str | None:
    slug = item.get("slug")
    if isinstance(slug, str) and slug:
        return slug
    uri = item.get("uri")
    if isinstance(uri, str) and "/reference/" in uri:
        return uri.split("/reference/", 1)[1].strip("/") or None
    return None


def _expected_schema_slugs(schema: dict[str, Any]) -> list[str]:
    """Derive ReadMe's default endpoint slugs from OpenAPI `operationId` or method+path."""
    paths = schema.get("paths")
    if not isinstance(paths, dict):
        return []

    http_methods = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
    slugs: list[str] = []
    for path_str, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method, op in path_item.items():
            if method.lower() not in http_methods or not isinstance(op, dict):
                continue
            op_id = op.get("operationId")
            raw = op_id if isinstance(op_id, str) and op_id else f"{method}_{path_str}"
            slug = re.sub(r"[^a-z0-9_-]+", "-", raw.lower()).strip("-")
            if slug:
                slugs.append(slug)
    return slugs


def _extract_info_version_from_text(text: str, is_json: bool) -> str | None:
    """Extract `info.version` from raw JSON or YAML OpenAPI text."""
    if is_json:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON OpenAPI schema: {exc}") from exc
        if isinstance(parsed, dict):
            info = parsed.get("info")
            if isinstance(info, dict) and info.get("version") is not None:
                return str(info["version"]).strip()
        return None

    try:
        import yaml  # type: ignore[import-untyped]

        parsed = yaml.safe_load(text)
        if isinstance(parsed, dict):
            info = parsed.get("info")
            if isinstance(info, dict) and info.get("version") is not None:
                return str(info["version"]).strip()
        return None
    except ImportError:
        pass
    except Exception as exc:
        raise ValueError(f"Malformed YAML OpenAPI schema: {exc}") from exc

    in_info = False
    info_indent = 0
    for raw_line in text.splitlines():
        clean_line = raw_line.split("#", 1)[0].rstrip()
        if not clean_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        content = clean_line.strip()
        if not in_info:
            if re.match(r"^info\s*:\s*$", content):
                in_info = True
                info_indent = indent
        else:
            if indent <= info_indent:
                in_info = False
                continue
            match = re.match(r"^version\s*:\s*(.+)$", content)
            if match:
                val = match.group(1).strip()
                if (val.startswith('"') and val.endswith('"')) or (
                    val.startswith("'") and val.endswith("'")
                ):
                    val = val[1:-1]
                return val.strip()
    return None


def _normalize_unique_id(raw_id: str, default_ext: str) -> str:
    """
    Ensure `unique_id` conforms to ReadMe API v2's required identifier pattern:
    lowercase characters ending in `.json`, `.yaml`, or `.yml`.
    """
    cleaned = raw_id.strip().lower()
    if not cleaned:
        raise ValueError("`unique_id` cannot be empty.")
    if not cleaned.endswith((".json", ".yaml", ".yml")):
        cleaned = f"{cleaned}.{default_ext.lstrip('.')}"
    return cleaned


def _prepare_multipart_payload(
    openapi_schema: str,
    unique_id: str | None,
    *,
    need_schema_version: bool = True,
) -> tuple[str, dict[str, Any], str | None]:
    """
    Validate OpenAPI text (`str`) and build `(readme_filename, multipart_dict, info_version)`.
    """
    if not isinstance(openapi_schema, str):
        raise TypeError(
            f"Expected `openapi_schema` to be text (`str`), got {type(openapi_schema).__name__}."
        )
    if not openapi_schema.strip():
        raise ValueError("`openapi_schema` text cannot be empty.")

    looks_like_json = openapi_schema.lstrip().startswith("{")
    default_ext = "json" if looks_like_json else "yaml"
    target_id = _normalize_unique_id(
        unique_id or f"openapi.{default_ext}", default_ext
    )
    schema_version = (
        _extract_info_version_from_text(openapi_schema, looks_like_json)
        if need_schema_version
        else None
    )
    schema_bytes = openapi_schema.encode("utf-8")
    mime = "application/json" if looks_like_json else "application/yaml"

    return target_id, {"schema": (target_id, schema_bytes, mime)}, schema_version


def _extract_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data", payload)
    if isinstance(data, list):
        return data[0] if data else {}
    return data


def _handle_http_error(
    response: requests.Response,
    action: str,
    branch: str | None,
    raise_on_error: bool,
) -> dict[str, Any]:
    status = response.status_code
    title: str | None = None
    detail: str | None = None

    try:
        body = response.json()
        if isinstance(body, dict):
            title = body.get("title")
            detail = body.get("detail")
            errors = body.get("errors")
            if errors and isinstance(errors, list):
                extra = "; ".join(str(e) for e in errors)
                detail = f"{detail} ({extra})" if detail else extra
    except ValueError:
        detail = response.text.strip() or response.reason

    if status == 401:
        error_msg = f"Invalid ReadMe API key (HTTP 401): {title or 'Unauthorized'}"
    elif status == 403:
        error_msg = f"Permission denied by ReadMe (HTTP 403): {title or 'Forbidden'}"
    else:
        error_msg = (
            f"ReadMe API error while {action} (HTTP {status}): "
            f"{title or response.reason}"
        )

    return _fail(
        error=error_msg,
        detail=detail,
        status_code=status,
        branch=branch,
        raise_on_error=raise_on_error,
    )


def _fail(
    *,
    error: str,
    detail: str | None,
    status_code: int | None,
    branch: str | None,
    raise_on_error: bool,
) -> dict[str, Any]:
    if raise_on_error:
        full_msg = f"{error} — {detail}" if detail else error
        raise ReadMeAPIError(full_msg, status_code=status_code, detail=detail)

    return {
        "ok": False,
        "status_code": status_code,
        "branch": branch,
        "error": error,
        "detail": detail,
        "portal_url": None,
        "reference_url": None,
        "page_urls": [],
        "uri": None,
        "data": None,
    }


def createDevPortal(locationDeclaration: dict, openApiSchema: str) -> Tuple[int, dict]:
    """
    Builds the API Gateway Developer Portal through readme.com

    Args:
        locationDeclaration (dict): Location declaration dictionary.
        openApiSchema (str): OpenAPI schema content string.

    Returns:
        Tuple[int, dict]: Status code and ReadMe publishing response payload.
    """
    readme_parms = locationDeclaration['apigateway']['developer_portal']['readme']

    branch = (readme_parms.get("branch") or "").strip() or None
    unique_id = (readme_parms.get("unique_id") or "").strip() or None

    result = publish_openapi_to_readme(
        openapi_schema=openApiSchema,
        api_key=readme_parms["api_key"],
        branch=branch,
        unique_id=unique_id,
    )

    if not 'ok' in result or not 'status_code' in result:
        return 400, {"message": result}

    return result['status_code'], result