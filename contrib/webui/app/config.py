"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the NGINX Declarative API v5.7 Web UI."""

    app_title: str = "NGINX Declarative API Studio"
    api_version: str = "v5.7"
    host: str = os.getenv("WEBUI_HOST", "0.0.0.0")
    port: int = int(os.getenv("WEBUI_PORT", "8080"))

    redis_host: str = os.getenv("REDIS_HOST", "localhost")
    redis_port: int = int(os.getenv("REDIS_PORT", "6379"))
    redis_db: int = int(os.getenv("REDIS_DB", "0"))
    redis_password: str | None = os.getenv("REDIS_PASSWORD") or None
    redis_key_prefix: str = os.getenv("REDIS_KEY_PREFIX", "ndapi:ui:v2")

    dapi_port: int = int(os.getenv("DAPI_PORT", "5000"))
    dapi_base_url: str = os.getenv(
        "DAPI_BASE_URL",
        f"http://{os.getenv('DAPI_HOST', 'localhost')}:{os.getenv('DAPI_PORT', '5000')}",
    )

    storage_secret: str = os.getenv("WEBUI_STORAGE_SECRET", "ndapi-ui-v2-session-secret")
    default_dark_mode: bool = _env_bool("WEBUI_DEFAULT_DARK", True)
    njs_bin: str = os.getenv("NJS_BIN", "")


def get_settings() -> Settings:
    """Return fresh Settings read from current environment variables."""
    return Settings(
        host=os.getenv("WEBUI_HOST", "0.0.0.0"),
        port=int(os.getenv("WEBUI_PORT", "8080")),
        redis_host=os.getenv("REDIS_HOST", "localhost"),
        redis_port=int(os.getenv("REDIS_PORT", "6379")),
        redis_db=int(os.getenv("REDIS_DB", "0")),
        redis_password=os.getenv("REDIS_PASSWORD") or None,
        redis_key_prefix=os.getenv("REDIS_KEY_PREFIX", "ndapi:ui:v2"),
        dapi_port=int(os.getenv("DAPI_PORT", "5000")),
        dapi_base_url=os.getenv(
            "DAPI_BASE_URL",
            f"http://{os.getenv('DAPI_HOST', 'localhost')}:{os.getenv('DAPI_PORT', '5000')}",
        ),
        storage_secret=os.getenv("WEBUI_STORAGE_SECRET", "ndapi-ui-v2-session-secret"),
        default_dark_mode=_env_bool("WEBUI_DEFAULT_DARK", True),
        njs_bin=os.getenv("NJS_BIN", ""),
    )
