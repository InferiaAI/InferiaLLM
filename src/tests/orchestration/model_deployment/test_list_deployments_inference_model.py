"""Test the dashboard list against a disposable PostgreSQL table."""

from contextlib import asynccontextmanager
import os

import asyncpg
from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio

from orchestration.models.model_deployment import deployment_server


@pytest_asyncio.fixture
async def directory():
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires TEST_DATABASE_URL")
    db = await asyncpg.connect(dsn)
    try:
        # A temporary table permits a realistic large page with no persistent writes.
        await db.execute("""
            CREATE TEMP TABLE model_deployments (LIKE public.model_deployments INCLUDING DEFAULTS);
            INSERT INTO model_deployments
                (deployment_id, model_name, inference_model, model_type, org_id,
                gpu_per_replica, replicas, configuration, created_at, pool_id)
            SELECT gen_random_uuid(), 'Service ' || n, 'repo/model', 'audio_generation',
                CASE WHEN n < 504 THEN 'a' ELSE 'b' END, 1, 1, '{"private":"config"}', now(),
                CASE WHEN n % 2 = 0 THEN '11111111-1111-1111-1111-111111111111'::uuid ELSE NULL END
            FROM generate_series(1, 510) n;
        """)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield db

        app = FastAPI()
        app.state.pool = Pool()
        app.include_router(deployment_server.router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://local",
            headers={"X-Organization-ID": "a"},
        ) as client:
            yield client
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_directory_scopes_pages_and_keeps_distinct_names(directory):
    async def page(offset):
        response = await directory.get(
            "/deployment/deployments",
            params={"org_id": "b", "offset": offset, "limit": 500},
        )
        assert response.status_code == 200
        assert response.json()["total"] == 503
        return response.json()["deployments"]

    first, last = await page(0), await page(500)
    assert (len(first), len(last)) == (500, 3)
    assert len({row["deployment_id"] for row in first + last}) == 503
    for row in first + last:
        assert row["org_id"] == "a"
        assert row["model_name"].startswith("Service ")
        assert row["inference_model"] == "repo/model"
        assert row["model_type"] == "audio_generation"
        assert "configuration" not in row
    assert await page(510) == []


@pytest.mark.asyncio
async def test_pool_filter_is_scoped_in_both_page_and_total(directory):
    pool = "11111111-1111-1111-1111-111111111111"
    route = "/deployment/deployments"
    for offset, size in ((0, 25), (250, 1), (275, 0)):
        response = await directory.get(
            route,
            params={"org_id": "b", "pool_id": pool, "limit": 25, "offset": offset},
        )
        assert response.status_code == 200
        page = response.json()
        assert page["total"] == 251
        assert len(page["deployments"]) == size
        for row in page["deployments"]:
            assert row["pool_id"] == pool and row["org_id"] == "a"
            assert "configuration" not in row
    assert (await directory.get(route, params={"pool_id": "wrong"})).status_code == 422
