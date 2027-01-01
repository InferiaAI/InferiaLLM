"""Isolated hosted gateway fixtures. Never run against a production database."""

import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from inferia_hosted import HostedExtension, accounts, config, ledger
from api_gateway.config import settings
from api_gateway.rbac import middleware


@pytest.fixture
def gateway():
    return FastAPI()


@pytest_asyncio.fixture
async def client(monkeypatch, gateway):
    dsn = os.getenv("INFERIA_HOSTED_TEST_DSN")
    if not dsn:
        pytest.skip("Set INFERIA_HOSTED_TEST_DSN to an isolated PostgreSQL test database")
    assert urlparse(dsn).path.startswith("/inferia_hosted_test")
    monkeypatch.setenv("INFERIA_HOSTED_ENABLED", "true")
    monkeypatch.setenv("INFERIA_HOSTED_SIGNUP_MODE", "public")
    monkeypatch.delenv("INFERIA_HOSTED_SUPPORT_EMAIL", raising=False)
    monkeypatch.setenv("INFERIA_HOSTED_MODELS_FILE", str(Path(__file__).parents[1] / "models.example.yaml"))
    monkeypatch.setenv("INFERIA_SERVING_LAB_KEY", "test-service-key")
    monkeypatch.setattr(config, "database_url", lambda: dsn)
    monkeypatch.setattr(settings, "superadmin_email", "owner@example.com")
    monkeypatch.setattr(middleware, "_auth_cache", {
        token: SimpleNamespace(user_id="operator-id", local_session=local, email="owner@example.com")
        for token, local in [("operator", True), ("sso", False)]
    })
    monkeypatch.setattr(accounts._auth_limit, "_store", {})
    monkeypatch.setattr(accounts._email_limit, "_store", {})
    extension = HostedExtension()
    await extension.migrate(dsn)
    await extension.migrate(dsn)
    app = gateway
    app.middleware("http")(middleware.auth_middleware)
    extension.mount(app)
    root = FastAPI()
    root.mount("/api", app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=root), base_url="http://example.com/api/hosted/"
        ) as http:
            # Each test uses its own signup policy in the disposable database.
            reset = await http.put("admin/signup", json={"mode": "public"}, headers={"Authorization": "Bearer operator"})
            assert reset.status_code == 200
            yield http
    assert app.state.hosted_client.is_closed
    assert ledger._pool is None
