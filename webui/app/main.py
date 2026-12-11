"""ASGI entrypoint combining FastAPI REST endpoints and the NiceGUI SPA."""

from __future__ import annotations

from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from nicegui import ui

from app import __version__
from app.api import router as api_router
from app.config import Settings, get_settings
from app.store import RedisStore
from app.ui.shell import mount_spa_page


def create_app(
    settings: Settings | None = None,
    store: RedisStore | None = None,
    mount_ui: bool = True,
) -> FastAPI:
    """Create and wire the FastAPI + NiceGUI application instance."""
    cfg = settings or get_settings()
    redis_store = store or RedisStore(settings=cfg)

    fastapi_app = FastAPI(
        title="NGINX Declarative API v5.7 Web UI & Profile Service",
        description=(
            "Pure-Python Single-Page Application and REST API for authoring NGINX Declarative API v5.7 "
            "Output Profiles (.output), Reusable Security/Traffic Profiles, API Gateways, and "
            "Reverse Proxy / Load Balancer Deployments (.declaration) backed by Redis."
        ),
        version=__version__,
        docs_url="/docs",
        redoc_url="/redoc",
    )
    fastapi_app.state.store = redis_store

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    fastapi_app.include_router(api_router)

    @fastapi_app.get("/healthz", tags=["Health"])
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "target_api": cfg.api_version}

    if mount_ui:
        mount_spa_page(redis_store)
        favicon_path = Path(__file__).resolve().parent.parent / "public" / "favicon.ico"
        ui.run_with(
            fastapi_app,
            title=cfg.app_title,
            favicon=favicon_path if favicon_path.exists() else "🚀",
            dark=cfg.default_dark_mode,
            storage_secret=cfg.storage_secret,
            show_welcome_message=False,
        )

    return fastapi_app


# Module-level ASGI app for `uvicorn app.main:app`
app = create_app()


def main() -> None:
    cfg = get_settings()
    uvicorn.run(
        "app.main:app",
        host=cfg.host,
        port=cfg.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
