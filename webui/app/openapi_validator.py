"""OpenAPI / Swagger v5.7 schema importer, validator, and contract inspector.

Supports OAS 2.0 (Swagger 2.0), OAS 3.0.x, OAS 3.1.x, and OAS 3.2.x in both YAML
and JSON (inline text, Base64, or remote HTTP(S) URL), matching the exact v5.7
``OpenAPIParser`` semantics documented in ``FEATURES.md``.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import unquote

import httpx
import yaml

STANDARD_HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "CONNECT", "OPTIONS", "TRACE", "PATCH")
HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
SUPPORTED_VERSIONS_PREFIX = ("2.0", "3.0", "3.1", "3.2")


def _decode_raw_input(raw_content: str) -> str:
    """Decode Base64 if *raw_content* is Base64-encoded YAML/JSON; otherwise return as-is."""
    stripped = raw_content.strip()
    if not stripped or stripped.startswith(("{", "openapi:", "swagger:", "---", "#")):
        return stripped
    try:
        decoded_bytes = base64.b64decode(stripped, validate=True)
        if base64.b64encode(decoded_bytes).decode("utf-8") == stripped:
            return decoded_bytes.decode("utf-8")
    except Exception:
        pass
    return stripped


def _parse_yaml_or_json(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Return ``(parsed_dict, detected_format, error_message)``."""
    if not text.strip():
        return None, "unknown", "Schema content is empty."
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj, "json", None
        return None, "json", "OpenAPI root document must be a JSON/YAML object."
    except Exception:
        pass

    try:
        obj = yaml.safe_load(text)
        if isinstance(obj, dict):
            return obj, "yaml", None
        return None, "yaml", "OpenAPI root document must be a YAML mapping/object."
    except yaml.YAMLError as exc:
        return None, "yaml", f"Invalid JSON or YAML syntax: {exc}"


def _resolve_server_url(url: str, variables: dict[str, Any] | None = None) -> str:
    if not url:
        return ""
    if not variables or not isinstance(variables, dict):
        return url

    def _replace_var(match: re.Match) -> str:
        var_name = match.group(1).strip()
        if var_name in variables and isinstance(variables[var_name], dict):
            var_obj = variables[var_name]
            if "default" in var_obj and var_obj["default"] is not None:
                return str(var_obj["default"])
            if isinstance(var_obj.get("enum"), list) and var_obj["enum"]:
                return str(var_obj["enum"][0])
        return match.group(0)

    return re.sub(r"\{([^{}]+)\}", _replace_var, url)


def _resolve_ref(root: dict[str, Any], ref: str, visited: set[str] | None = None) -> Any | None:
    if not isinstance(ref, str) or not ref.startswith("#"):
        return None
    visited = visited or set()
    if ref in visited:
        return None
    visited.add(ref)

    if ref in ("#", "#/"):
        target: Any = root
    elif ref.startswith("#/"):
        target = root
        for part in ref[2:].split("/"):
            key = unquote(part).replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and key in target:
                target = target[key]
            elif isinstance(target, list):
                try:
                    target = target[int(key)]
                except (ValueError, IndexError):
                    return None
            else:
                return None
    else:
        return None

    if isinstance(target, dict) and isinstance(target.get("$ref"), str):
        resolved_next = _resolve_ref(root, target["$ref"], visited)
        if resolved_next is None:
            return None
        if isinstance(resolved_next, dict):
            merged = dict(resolved_next)
            for k, v in target.items():
                if k != "$ref":
                    merged[k] = v
            return merged
        return resolved_next
    return target


def _deref_shallow(root: dict[str, Any], obj: Any) -> Any:
    if isinstance(obj, dict) and isinstance(obj.get("$ref"), str):
        resolved = _resolve_ref(root, obj["$ref"])
        if resolved is None:
            return obj
        if isinstance(resolved, dict):
            merged = dict(resolved)
            for k, v in obj.items():
                if k != "$ref":
                    merged[k] = v
            return merged
        return resolved
    return obj


def inspect_openapi_dict(spec: dict[str, Any], fmt: str = "yaml") -> dict[str, Any]:
    """Validate and extract rich v5.7 API Gateway metadata from a parsed OpenAPI dict."""
    errors: list[str] = []
    warnings: list[str] = []

    if "swaggerVersion" in spec and "apis" in spec:
        return {
            "valid": False,
            "format": fmt,
            "errors": ["Swagger 1.x / 1.2 is not supported in NGINX Declarative API v5.7."],
            "warnings": [],
        }

    raw_version = spec.get("openapi") or spec.get("swagger")
    if not raw_version or not isinstance(raw_version, str):
        errors.append("Missing required 'openapi' (3.x) or 'swagger' ('2.0') version field.")
        version = ""
    else:
        version = raw_version.strip()
        if not version.startswith(SUPPORTED_VERSIONS_PREFIX):
            errors.append(
                f"Unsupported OpenAPI/Swagger version '{version}'. Supported in v5.7: 2.0, 3.0.x, 3.1.x, 3.2.x."
            )

    info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
    title = str(info.get("title") or "Untitled API")
    api_version = str(info.get("version") or "")
    description = str(info.get("description") or "")

    if not info:
        warnings.append("Missing 'info' metadata section.")

    # Resolve servers (OAS 3.x servers[] or Swagger 2.0 host/basePath/schemes)
    servers: list[dict[str, str]] = []
    if isinstance(spec.get("servers"), list):
        for s in spec["servers"]:
            if isinstance(s, dict):
                resolved = _resolve_server_url(str(s.get("url") or ""), s.get("variables"))
                if resolved:
                    servers.append(
                        {
                            "url": resolved,
                            "name": str(s.get("name") or ""),
                            "description": str(s.get("description") or ""),
                        }
                    )
    elif "swagger" in spec or "host" in spec:
        host = str(spec.get("host") or "").strip()
        base_path = str(spec.get("basePath") or "").strip().strip("/")
        norm_bp = f"/{base_path}" if base_path else ""
        if host:
            raw_schemes = spec.get("schemes") if isinstance(spec.get("schemes"), list) else []
            schemes = [s.lower() for s in raw_schemes if isinstance(s, str) and s.lower() in ("http", "https")]
            scheme = schemes[0] if schemes else ("http" if (":" in host and not host.endswith(":443")) else "https")
            servers.append({"url": f"{scheme}://{host}{norm_bp}", "name": "swagger-host", "description": ""})
        elif norm_bp:
            servers.append({"url": norm_bp, "name": "swagger-basePath", "description": ""})

    if not servers or not any(s["url"].startswith(("http://", "https://")) for s in servers):
        warnings.append(
            "No absolute http(s):// server URL found in spec; provide a fallback Destination Server URL in API Gateway settings."
        )

    if "webhooks" in spec:
        warnings.append("Top-level 'webhooks' are ignored by NGINX Declarative API v5.7.")

    raw_paths = spec.get("paths")
    if raw_paths is None:
        if version.startswith("3.1") or version.startswith("3.2"):
            raw_paths = {}
            warnings.append("Schema omits 'paths' (allowed in OAS 3.1+, results in 0 routes).")
        else:
            errors.append("Missing required 'paths' object.")
            raw_paths = {}
    elif not isinstance(raw_paths, dict):
        errors.append("'paths' must be an object mapping URI templates to Path Item objects.")
        raw_paths = {}

    endpoints: list[dict[str, Any]] = []
    path_list: list[str] = []
    total_operations = 0
    body_schema_ops = 0
    enforced_param_count = 0

    for path_key, path_item in raw_paths.items():
        if not isinstance(path_key, str) or not path_key.startswith("/"):
            errors.append(f"Invalid path key '{path_key}': OpenAPI paths must start with '/'.")
            continue
        path_list.append(path_key)
        if not isinstance(path_item, dict):
            continue
        if "$ref" in path_item:
            warnings.append(f"Path '{path_key}' uses pathItem.$ref which is not dereferenced in v5.7.")

        path_params = path_item.get("parameters") if isinstance(path_item.get("parameters"), list) else []
        ops_to_check: list[tuple[str, dict[str, Any], bool]] = []

        for k, v in path_item.items():
            if isinstance(v, dict) and k.upper() in STANDARD_HTTP_METHODS:
                ops_to_check.append((k.upper(), v, False))

        add_ops = path_item.get("additionalOperations")
        if isinstance(add_ops, dict):
            seen_upper = {m for m, _, _ in ops_to_check}
            for custom_m, custom_v in add_ops.items():
                if not isinstance(custom_m, str) or not isinstance(custom_v, dict):
                    continue
                if custom_m.upper() == "QUERY":
                    warnings.append(f"Path '{path_key}': OAS 3.2 QUERY method is ignored (not supported by NGINX).")
                    continue
                if custom_m.upper() not in seen_upper and HTTP_TOKEN_RE.match(custom_m):
                    ops_to_check.append((custom_m.upper(), custom_v, True))

        methods_summary: list[dict[str, Any]] = []
        for method_name, op_obj, is_custom in ops_to_check:
            total_operations += 1
            op_params = op_obj.get("parameters") if isinstance(op_obj.get("parameters"), list) else []
            all_params = [_deref_shallow(spec, p) for p in (*op_params, *path_params) if isinstance(p, dict)]

            req_query_headers = [
                p.get("name", "")
                for p in all_params
                if p.get("required") and str(p.get("in", "")).lower() in ("query", "header")
            ]
            enforced_param_count += len(req_query_headers)

            has_body_schema = False
            content_types: list[str] = []
            raw_rb = _deref_shallow(spec, op_obj.get("requestBody")) if isinstance(op_obj.get("requestBody"), dict) else {}
            if isinstance(raw_rb, dict) and isinstance(raw_rb.get("content"), dict):
                for ct, media_obj in raw_rb["content"].items():
                    content_types.append(ct)
                    deref_media = _deref_shallow(spec, media_obj)
                    if isinstance(deref_media, dict) and "schema" in deref_media:
                        has_body_schema = True
            else:
                body_params = [p for p in all_params if str(p.get("in", "")).lower() == "body"]
                if body_params:
                    consumes = op_obj.get("consumes") or spec.get("consumes") or ["*/*"]
                    content_types.extend(str(c) for c in consumes if isinstance(c, str))
                    if any("schema" in bp for bp in body_params):
                        has_body_schema = True

            if has_body_schema:
                body_schema_ops += 1

            responses = op_obj.get("responses") if isinstance(op_obj.get("responses"), dict) else {}
            methods_summary.append(
                {
                    "method": method_name,
                    "custom": is_custom,
                    "summary": str(op_obj.get("summary") or op_obj.get("operationId") or ""),
                    "required_params": req_query_headers,
                    "has_body_schema": has_body_schema,
                    "content_types": content_types,
                    "response_codes": [str(rc) for rc in responses.keys()],
                }
            )

        endpoints.append({"path": path_key, "methods": methods_summary})

    return {
        "valid": len(errors) == 0,
        "format": fmt,
        "spec_version": version,
        "title": title,
        "api_version": api_version,
        "description": description,
        "servers": servers,
        "paths": path_list,
        "endpoints": endpoints,
        "stats": {
            "path_count": len(path_list),
            "operation_count": total_operations,
            "body_schema_operations": body_schema_ops,
            "enforced_required_params": enforced_param_count,
        },
        "errors": errors,
        "warnings": warnings,
    }


def validate_openapi_source(
    source_type: str,
    content: str,
    fetch_remote: bool = True,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Validate an OpenAPI specification supplied as inline text/Base64 or remote URL.

    Args:
        source_type: ``"inline"`` (raw YAML/JSON or Base64) or ``"url"`` (HTTP/HTTPS URL).
        content: Raw YAML/JSON text, Base64 string, or remote URL.
        fetch_remote: When True and ``source_type == "url"``, fetch and parse the remote spec.
        timeout: HTTP timeout in seconds for remote fetches.
    """
    cleaned = (content or "").strip()
    if not cleaned:
        return {"valid": False, "errors": ["OpenAPI content or URL is required."], "warnings": []}

    if source_type == "url" or cleaned.lower().startswith(("http://", "https://")):
        if not cleaned.lower().startswith(("http://", "https://")):
            return {"valid": False, "errors": ["Remote OpenAPI URL must start with http:// or https://."], "warnings": []}
        if not fetch_remote:
            return {
                "valid": True,
                "format": "url",
                "spec_version": "remote",
                "title": "Remote GitOps OpenAPI Reference",
                "api_version": "",
                "description": cleaned,
                "servers": [],
                "paths": [],
                "endpoints": [],
                "stats": {
                    "path_count": 0,
                    "operation_count": 0,
                    "body_schema_operations": 0,
                    "enforced_required_params": 0,
                },
                "errors": [],
                "warnings": ["Remote URL saved as Source of Truth reference without live fetch."],
                "declaration_content": cleaned,
            }
        try:
            resp = httpx.get(cleaned, timeout=timeout, follow_redirects=True)
            resp.raise_for_status()
            raw_text = resp.text
        except Exception as exc:
            return {
                "valid": False,
                "format": "url",
                "errors": [f"Failed to fetch remote OpenAPI URL ({cleaned}): {exc}"],
                "warnings": [
                    "Tip: Disable 'Live Fetch Remote URL' if the URL is only reachable inside the target GitOps network."
                ],
            }
        parsed, fmt, err = _parse_yaml_or_json(raw_text)
        if err or parsed is None:
            return {"valid": False, "format": fmt, "errors": [err or "Failed to parse remote OpenAPI spec."], "warnings": []}
        result = inspect_openapi_dict(parsed, fmt=fmt)
        result["declaration_content"] = cleaned
        return result

    decoded_text = _decode_raw_input(cleaned)
    parsed, fmt, err = _parse_yaml_or_json(decoded_text)
    if err or parsed is None:
        return {"valid": False, "format": fmt, "errors": [err or "Invalid OpenAPI document."], "warnings": []}

    result = inspect_openapi_dict(parsed, fmt=fmt)
    result["declaration_content"] = base64.b64encode(decoded_text.encode("utf-8")).decode("utf-8")
    result["decoded_text"] = decoded_text
    return result
