"""Check external endpoint listing against PostgreSQL in an isolated session."""
import os
from uuid import uuid4

import asyncpg
import pytest

from orchestration.repositories.model_deployment_repo import ModelDeploymentRepository


@pytest.mark.asyncio
async def test_external_pages_are_scoped_counted_and_do_not_read_secrets():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires TEST_DATABASE_URL with the Inferia schema")
    pool_id = uuid4()
    async with asyncpg.create_pool(dsn, min_size=1, max_size=1) as pool:
        async with pool.acquire() as conn:
            await conn.execute(
                "CREATE TEMP TABLE model_deployments (LIKE public.model_deployments INCLUDING DEFAULTS)"
            )
            # Unreadable ciphertext, a provider with no explicit URL, and a
            # stopped deployment must not interfere with listing and counting.
            await conn.execute("""
                INSERT INTO model_deployments
                    (deployment_id, model_name, org_id, pool_id, model_id, endpoint,
                     state, replicas, gpu_per_replica, configuration, auto_replica_enabled)
                SELECT gen_random_uuid(), name, org, pool, model, url, state, 1, 0, '{"data":"opaque"}',
                       name = 'internal'
                FROM (VALUES
                    ('direct', 'a', NULL, NULL, 'https://example.com/v1', 'RUNNING'),
                    ('provider', 'a', NULL, NULL, NULL, 'STOPPED'),
                    ('internal', 'a', $1::uuid, NULL, 'http://worker', 'RUNNING'),
                    ('registry', 'a', NULL, gen_random_uuid(), NULL, 'PENDING'),
                    ('other', 'b', NULL, NULL, 'https://example.org/v1', 'RUNNING')
                ) AS sample(name, org, pool, model, url, state)
            """, pool_id)

        repo = ModelDeploymentRepository(pool, event_bus=None)
        rows = (await repo.list_page("a", limit=10, offset=0))["deployments"]
        assert {r["model_name"]: r["is_external"] for r in rows} == {
            "direct": True, "provider": True, "internal": False, "registry": False,
        }
        assert all("configuration" not in r for r in rows)
        assert [r["model_name"] for r in rows if r["auto_replica_enabled"]] == ["internal"]
        first = await repo.list_page("a", limit=1, offset=0, external_only=True)
        last = await repo.list_page("a", limit=2, offset=1, external_only=True)
        assert first["total"] == last["total"] == 2
        assert first["deployments"] + last["deployments"] == [r for r in rows if r["is_external"]]
        assert await repo.list_page("a", limit=1, offset=10, external_only=True) == {
            "deployments": [], "total": 2,
        }
        page = await repo.list_page("a", limit=1, offset=0, pool_id=pool_id)
        assert page["total"] == 1 and page["deployments"][0]["model_name"] == "internal"
        with pytest.raises(ValueError):
            await repo.list_page("a", limit=1, offset=0, pool_id=pool_id, external_only=True)
