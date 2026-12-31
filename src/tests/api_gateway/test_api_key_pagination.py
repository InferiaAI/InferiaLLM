"""Exercise the key list route, SQL page order, response schema and CORS headers."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine

from api_gateway.management import api_keys
from common.app_setup import setup_cors


@pytest.mark.asyncio
async def test_api_keys_count_and_page_belong_to_the_current_organization(monkeypatch):
    viewer = SimpleNamespace(org_id="a", roles=[], permissions=["api_key:list"])
    monkeypatch.setattr(api_keys, "get_current_user_context", lambda request: viewer)
    app = FastAPI()
    origin = "https://console.example"
    setup_cors(app, origin)
    app.include_router(api_keys.router)
    table = api_keys.DBApiKey.__table__
    with create_engine("sqlite://").begin() as connection:
        table.create(connection)
        connection.execute(
            table.insert(),
            [
                dict(id=key, org_id=org, name=key, key_hash=key, prefix="sk-",
                     is_active=active, created_at=datetime(2026, 1, day))
                for key, org, active, day in (
                    ("c", "a", True, 1),
                    ("b", "a", False, 1),
                    ("d", "a", True, 2),
                    ("foreign", "b", True, 3),
                )
            ],
        )
        session = SimpleNamespace(
            execute=AsyncMock(side_effect=connection.execute),
            scalar=AsyncMock(side_effect=connection.scalar),
        )
        app.dependency_overrides[api_keys.get_db] = lambda: session
        async with AsyncClient(
            transport=ASGITransport(app), base_url="https://gateway.example", headers={"Origin": origin}
        ) as client:
            for skip, expected in ((0, ["d", "b"]), (2, ["c"]), (4, [])):
                response = await client.get("/api-keys", params={"skip": skip, "limit": 2})
                assert response.status_code == 200
                assert response.headers["x-total-count"] == "3"
                assert response.headers["access-control-expose-headers"] == "X-Total-Count"
                assert response.headers["access-control-allow-origin"] == origin
                assert [key["id"] for key in response.json()] == expected
                for key in response.json():
                    assert set(key) == {"id", "name", "prefix", "created_at", "last_used_at", "is_active"}

            viewer.org_id = None
            response = await client.get("/api-keys")
            assert response.json() == []
            assert response.headers["x-total-count"] == "0"
            viewer.permissions = []
            denied = await client.get("/api-keys")
            assert denied.status_code == 403
            assert "x-total-count" not in denied.headers
