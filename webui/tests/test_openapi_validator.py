"""Unit tests for v5.7 OpenAPI 2.0, 3.0.x, 3.1.x, and 3.2.x validation & inspection."""

from __future__ import annotations

import base64
import json

from app.openapi_validator import validate_openapi_source
from app.ui.apigw_view import SAMPLE_PETSTORE_OAS31


def test_validate_oas31_yaml_inline() -> None:
    res = validate_openapi_source("inline", SAMPLE_PETSTORE_OAS31)
    assert res["valid"] is True
    assert res["spec_version"] == "3.1.0"
    assert res["stats"]["path_count"] == 2
    assert res["stats"]["operation_count"] == 4
    assert res["stats"]["body_schema_operations"] == 1
    assert res["stats"]["enforced_required_params"] == 2
    assert res["servers"][0]["url"] == "https://inventory.internal.example.com:8443/api"
    assert res["declaration_content"] == base64.b64encode(SAMPLE_PETSTORE_OAS31.strip().encode()).decode()


def test_validate_swagger20_json_and_base64() -> None:
    swagger2 = {
        "swagger": "2.0",
        "info": {"title": "Legacy Orders", "version": "1.0"},
        "host": "orders.internal:8080",
        "basePath": "/api",
        "schemes": ["http"],
        "consumes": ["application/json"],
        "paths": {
            "/orders": {
                "post": {
                    "parameters": [
                        {
                            "name": "payload",
                            "in": "body",
                            "required": True,
                            "schema": {"type": "object", "required": ["sku"]},
                        }
                    ],
                    "responses": {"201": {"description": "Created"}},
                }
            }
        },
    }
    b64_doc = base64.b64encode(json.dumps(swagger2).encode()).decode()
    res = validate_openapi_source("inline", b64_doc)
    assert res["valid"] is True
    assert res["spec_version"] == "2.0"
    assert res["servers"][0]["url"] == "http://orders.internal:8080/api"
    assert res["stats"]["body_schema_operations"] == 1


def test_validate_oas32_additional_operations_and_query_warning() -> None:
    oas32 = """
openapi: 3.2.0
info:
  title: Cache Edge API
  version: 2.0.0
servers:
  - url: https://{env}.example.com
    variables:
      env:
        default: prod
paths:
  /cache/items:
    get:
      responses:
        '200':
          description: OK
    additionalOperations:
      PURGE:
        responses:
          '204':
            description: Purged
      QUERY:
        responses:
          '200':
            description: Ignored in NGINX
"""
    res = validate_openapi_source("inline", oas32)
    assert res["valid"] is True
    assert res["spec_version"] == "3.2.0"
    assert res["servers"][0]["url"] == "https://prod.example.com"
    methods = [m["method"] for m in res["endpoints"][0]["methods"]]
    assert "GET" in methods
    assert "PURGE" in methods
    assert "QUERY" not in methods
    assert any("QUERY" in w for w in res["warnings"])


def test_reject_swagger_1x_and_malformed_yaml() -> None:
    res_1x = validate_openapi_source("inline", '{"swaggerVersion": "1.2", "apis": []}')
    assert res_1x["valid"] is False
    assert any("1.2" in e for e in res_1x["errors"])

    res_bad = validate_openapi_source("inline", "openapi: [unclosed")
    assert res_bad["valid"] is False


def test_remote_gitops_url_without_live_fetch() -> None:
    url = "https://gitops.example.com/specs/payments-v3.yaml"
    res = validate_openapi_source("url", url, fetch_remote=False)
    assert res["valid"] is True
    assert res["declaration_content"] == url
