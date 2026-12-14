"""
Unit tests for v5.7 Layer 4 (TCP and UDP stream) server access/error logging,
custom stream log formats in nginx.conf, and Postman v5.7 Stream server examples.
"""
import base64
import json
import os
import re
import pytest

from NcgConfig import NcgConfig
from V5_7_NginxConfigDeclaration import ConfigDeclaration
from V5_7_ConfigBuilder import ConfigBuildContext, build_config_files
import V5_7_CreateConfig
import v5_7.MiscUtils

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


@pytest.fixture(autouse=True)
def setup_ncg_config():
    NcgConfig._instance = None
    NcgConfig(os.path.join(REPO_ROOT, "etc", "config.yaml"))
    NcgConfig.config['templates']['root_dir'] = os.path.join(REPO_ROOT, 'templates')


def _decode_stream_server_file(ctx: ConfigBuildContext, server_name: str) -> str:
    target = next(
        f for f in ctx.configFiles['files']
        if server_name in f['name']
    )
    return base64.b64decode(target['contents']).decode()


class TestV57StreamServerLogging:
    def test_tcp_and_udp_stream_logging_config_rendering(self):
        raw_decl = {
            "output": {
                "type": "nms",
                "nms": {
                    "url": "https://nim.example.com",
                    "username": "admin",
                    "password": "secret",
                    "instancegroup": "stream-group",
                },
            },
            "declaration": {
                "layer4": {
                    "servers": [
                        {
                            "name": "tcp_default_fmt",
                            "listen": {"address": "5432", "protocol": "tcp"},
                            "upstream": "pg_pool",
                            "log": {
                                "access": {
                                    "destination": "/var/log/nginx/pg-access.log",
                                },
                                "error": {
                                    "destination": "/var/log/nginx/pg-error.log",
                                    "level": "warn",
                                },
                            },
                        },
                        {
                            "name": "udp_custom_fmt",
                            "listen": {"address": "5353", "protocol": "udp"},
                            "upstream": "dns_pool",
                            "log": {
                                "access": {
                                    "destination": "syslog:server=127.0.0.1:514",
                                    "format": "stream_json",
                                    "condition": "$loggable",
                                },
                                "error": {
                                    "destination": "stderr",
                                    "level": "notice",
                                },
                            },
                        },
                        {
                            "name": "tcp_access_off",
                            "listen": {"address": "6379", "protocol": "tcp"},
                            "upstream": "pg_pool",
                            "log": {
                                "access": {
                                    "destination": "off",
                                },
                            },
                        },
                    ],
                    "upstreams": [
                        {
                            "name": "pg_pool",
                            "origin": [{"server": "10.0.1.10:5432"}],
                        },
                        {
                            "name": "dns_pool",
                            "origin": [{"server": "10.0.2.10:53"}],
                        },
                    ],
                    "logformats": [
                        {
                            "name": "stream_json",
                            "escape": "json",
                            "format": '{"client":"$remote_addr","proto":"$protocol","status":"$status"}',
                        }
                    ],
                }
            },
        }

        validated = ConfigDeclaration.model_validate(raw_decl)
        dumped = validated.model_dump()

        ctx = ConfigBuildContext(dumped, 'v5.7')
        err = build_config_files(ctx)
        assert err is None

        tcp_conf = _decode_stream_server_file(ctx, "tcp_default_fmt")
        # Default LogAccess.format ("combined") maps to built-in stream-main in NGINX stream context
        assert "access_log /var/log/nginx/pg-access.log stream-main;" in tcp_conf
        assert "error_log /var/log/nginx/pg-error.log warn;" in tcp_conf

        udp_conf = _decode_stream_server_file(ctx, "udp_custom_fmt")
        assert "listen 5353 udp;" in udp_conf
        assert "access_log syslog:server=127.0.0.1:514 stream_json if=$loggable;" in udp_conf
        assert "error_log stderr notice;" in udp_conf

        off_conf = _decode_stream_server_file(ctx, "tcp_access_off")
        assert "access_log off;" in off_conf

        # Also verify nginx.conf renders layer4.logformats inside stream {} even when declaration.http is None
        nginx_main_tmpl = ctx.j2_env.get_template(NcgConfig.config['templates']['nginxmain'])
        rendered_main = nginx_main_tmpl.render(
            nginxconf={
                'mainhttpfile': NcgConfig.config['nms']['staged_config_http_filename'],
                'mainstreamfile': NcgConfig.config['nms']['staged_config_stream_filename'],
                'modules': [],
                'license': None,
            },
            d={
                'http': v5_7.MiscUtils.getDictKey(dumped, 'declaration.http'),
                'layer4': v5_7.MiscUtils.getDictKey(dumped, 'declaration.layer4'),
            },
        )
        assert "stream {" in rendered_main
        assert "log_format  stream-main" in rendered_main
        assert "log_format stream_json escape=json" in rendered_main

    def test_layer4_patch_supports_logformats_and_server_log(self):
        base_decl = {
            "declaration": {
                "layer4": {
                    "servers": [
                        {
                            "name": "tcp_app",
                            "listen": {"address": "9000", "protocol": "tcp"},
                            "upstream": "tcp_pool",
                            "log": None,
                        }
                    ],
                    "upstreams": [
                        {"name": "tcp_pool", "origin": [{"server": "10.0.0.10:9000"}]}
                    ],
                    "logformats": [],
                }
            }
        }
        patch_decl = {
            "declaration": {
                "layer4": {
                    "servers": [
                        {
                            "name": "tcp_app",
                            "listen": {"address": "9000", "protocol": "tcp"},
                            "upstream": "tcp_pool",
                            "log": {
                                "access": {"destination": "/var/log/nginx/tcp.log", "format": "l4_audit"},
                                "error": {"destination": "/var/log/nginx/tcp-err.log", "level": "info"},
                            },
                        }
                    ],
                    "logformats": [
                        {"name": "l4_audit", "escape": "default", "format": "$remote_addr $protocol $status"}
                    ],
                }
            }
        }
        updated = V5_7_CreateConfig._apply_layer4_patches(patch_decl, base_decl)
        assert updated["declaration"]["layer4"]["servers"][0]["log"]["access"]["format"] == "l4_audit"
        assert len(updated["declaration"]["layer4"]["logformats"]) == 1
        assert updated["declaration"]["layer4"]["logformats"][0]["name"] == "l4_audit"

    def test_postman_v57_stream_server_examples_nim_and_nginxone_validate(self):
        postman_path = os.path.join(
            REPO_ROOT, "contrib", "postman", "NGINX Declarative API.postman_collection.json"
        )
        with open(postman_path, encoding="utf-8") as fh:
            coll = json.load(fh)

        v57_folder = next(item for item in coll["item"] if item.get("name") == "v5.7")
        targets = {}
        for platform_folder in v57_folder["item"]:
            pname = platform_folder.get("name")
            if pname in ("NGINX Instance Manager", "NGINX One Console"):
                stream_folder = next(
                    sub for sub in platform_folder["item"] if sub.get("name") == "Stream server"
                )
                targets[pname] = stream_folder["item"]

        assert set(targets.keys()) == {"NGINX Instance Manager", "NGINX One Console"}

        var_subs = {
            "{{nim_host}}": "https://nim.example.com",
            "{{nim_url}}": "https://nim.example.com",
            "{{nim_username}}": "admin",
            "{{nim_password}}": "secret",
            "{{nim_instancegroup}}": "lab-ig",
            "{{nginxone_url}}": "https://console.nginxlab.net",
            "{{nginxone_namespace}}": "default",
            "{{nginxone_token}}": "n1-api-token",
            "{{nginxone_configsyncgroup}}": "lab-csg",
            "{{source_of_truth_host}}": "http://sot.example.com",
            "{{github_gitops_root}}": "https://raw.githubusercontent.com/f5devcentral/NGINX-Declarative-API/main/contrib/gitops",
            "{{ngc_api_version}}": "v5.7",
        }

        for pname, items in targets.items():
            create_reqs = [
                req for req in items
                if req.get("request", {}).get("method") == "POST"
            ]
            assert len(create_reqs) >= 2, f"Expected >=2 POST requests in {pname} -> Stream server"
            for req in create_reqs:
                raw_body = req["request"]["body"]["raw"]
                for k, v in var_subs.items():
                    raw_body = raw_body.replace(k, v)
                payload = json.loads(raw_body)
                parsed = ConfigDeclaration.model_validate(payload)
                # Every v5.7 Stream server POST example must demonstrate L4 server logging
                servers = parsed.declaration.layer4.servers
                assert len(servers) >= 1
                assert all(srv.log is not None for srv in servers), (
                    f"{pname} -> {req['name']} missing server.log"
                )
                assert all(
                    srv.log.access is not None and srv.log.error is not None
                    for srv in servers
                )
