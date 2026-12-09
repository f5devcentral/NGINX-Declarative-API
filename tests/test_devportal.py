"""Unit tests for Developer Portal configuration and ReadMe/Redocly helpers."""

import importlib
import json
import os
from unittest.mock import MagicMock, patch

import pytest

from NcgConfig import NcgConfig
import v5_5.DevPortal as devportal_v55
import v5_6.DevPortal as devportal_v56
import v5_7.DevPortalReadme as devportal_readme_v57
import v5_7.DevPortalRedocly as devportal_redocly_v57

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestDevPortalReadmeImportAndConfig:
    def test_import_without_initialized_ncg_config(self):
        saved_instance = NcgConfig._instance
        saved_config = NcgConfig.config
        try:
            NcgConfig._instance = None
            NcgConfig.config = {}
            reloaded = importlib.reload(devportal_readme_v57)
            assert reloaded._get_readme_api_base_url() == "https://api.readme.com/v2"
        finally:
            NcgConfig._instance = saved_instance
            NcgConfig.config = saved_config

    def test_readme_api_base_url_reads_config_dynamically(self):
        saved_config = NcgConfig.config
        try:
            NcgConfig.config = {
                "devportal": {
                    "readme": {
                        "api_base_url": "https://custom.readme.example/v2/"
                    }
                }
            }
            assert (
                devportal_readme_v57._get_readme_api_base_url()
                == "https://custom.readme.example/v2"
            )
        finally:
            NcgConfig.config = saved_config

    def test_create_dev_portal_normalizes_empty_branch_and_unique_id(self):
        schema_json = json.dumps(
            {
                "openapi": "3.0.0",
                "info": {"title": "Sample API", "version": "1.2.3"},
                "paths": {},
            }
        )
        loc = {
            "apigateway": {
                "developer_portal": {
                    "enabled": True,
                    "type": "readme",
                    "readme": {
                        "api_key": "",
                        "branch": "",
                        "unique_id": "",
                    },
                }
            }
        }
        # Empty branch ("") must fall back to OpenAPI info.version ("1.2.3")
        # rather than failing SemVer validation on "", then fail at missing API key (401).
        status, result = devportal_readme_v57.createDevPortal(
            locationDeclaration=loc,
            openApiSchema=schema_json,
        )
        assert status == 401
        assert result["branch"] == "1.2.3"
        assert "Missing ReadMe API key" in result["error"]


class TestRedoclyDevPortalConfigCompatibility:
    @pytest.mark.parametrize("module", [devportal_v55, devportal_v56, devportal_redocly_v57])
    def test_build_dev_portal_uses_nested_redocly_config(self, module):
        NcgConfig._instance = None
        NcgConfig(os.path.join(REPO_ROOT, "etc", "config.yaml"))

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"devportal": "<html>ok</html>"}'

        with patch.object(module.requests, "post", return_value=mock_resp) as mock_post:
            status, payload = module.buildDevPortal('{"openapi": "3.0.0"}')

        assert status == 200
        assert payload == {"devportal": "<html>ok</html>"}
        called_url = mock_post.call_args[0][0]
        assert called_url == "http://devportal:5000/v1/devportal"

    @pytest.mark.parametrize("module", [devportal_v55, devportal_v56])
    def test_build_dev_portal_supports_legacy_flat_config(self, module):
        saved_config = NcgConfig.config
        try:
            NcgConfig.config = {
                "devportal": {
                    "host": "legacy-devportal",
                    "port": 5000,
                    "uri": "/v1/devportal",
                }
            }
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.text = '{"devportal": "<html>legacy</html>"}'

            with patch.object(module.requests, "post", return_value=mock_resp) as mock_post:
                status, payload = module.buildDevPortal('{"openapi": "3.0.0"}')

            assert status == 200
            assert payload == {"devportal": "<html>legacy</html>"}
            called_url = mock_post.call_args[0][0]
            assert called_url == "http://legacy-devportal:5000/v1/devportal"
        finally:
            NcgConfig.config = saved_config
