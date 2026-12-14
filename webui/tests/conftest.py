"""Pytest fixtures for NGINX Declarative API Web UI v2."""

from __future__ import annotations

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import RedisStore


@pytest.fixture()
def fake_store() -> RedisStore:
    fake_client = fakeredis.FakeRedis(decode_responses=True)
    settings = Settings(
        redis_host="fake-redis",
        redis_port=6379,
        redis_key_prefix="test:ndapi:ui:v2",
        dapi_base_url="http://localhost:5000",
    )
    return RedisStore(settings=settings, client=fake_client)


@pytest.fixture()
def api_client(fake_store: RedisStore) -> TestClient:
    test_app = create_app(settings=fake_store.settings, store=fake_store, mount_ui=False)
    return TestClient(test_app)
