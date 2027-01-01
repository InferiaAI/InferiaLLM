"""Exercise dashboard paging on an isolated inventory in one PostgreSQL session."""
import os

import asyncpg
import pytest

from orchestration.repositories.pool_repo import ComputePoolRepository


@pytest.mark.asyncio
async def test_pool_paging_and_search_are_owner_scoped():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires TEST_DATABASE_URL with the Inferia schema")
    async with asyncpg.create_pool(dsn, min_size=1, max_size=1) as pool:
        async with pool.acquire() as conn:
            # Shadow both tables only for the duration of this connection.
            await conn.execute("""
                CREATE TEMP TABLE compute_pools (LIKE public.compute_pools INCLUDING DEFAULTS);
                CREATE TEMP TABLE provider_resources (gpu_type text, gpu_memory_gb integer);
                INSERT INTO provider_resources VALUES ('A100', 80), ('H100', 80);
                INSERT INTO compute_pools
                    (pool_name, provider, owner_type, owner_id, scheduling_policy, allowed_gpu_types)
                SELECT 'pool-' || n, 'worker', 'organization', 'a', '{}', ARRAY['A100']
                FROM generate_series(1, 105) n;
                INSERT INTO compute_pools
                    (pool_name, provider, owner_type, owner_id, scheduling_policy, is_active)
                VALUES
                    ('other', 'worker', 'organization', 'b', '{}', TRUE),
                    ('inactive', 'worker', 'organization', 'a', '{}', FALSE),
                    ('internal', 'worker', 'system', 'a', '{}', TRUE),
                    ('west_1%', 'worker', 'user', 'a', '{}', TRUE);
                -- Search also matches IDs. A random UUID can include "a100".
                UPDATE compute_pools SET id='00000000-0000-4000-8000-000000000106'
                WHERE pool_name='west_1%';
            """)

        repo = ComputePoolRepository(pool)
        first, total, gpu_types = await repo.list_page("a", limit=100, offset=0)
        last, count, _ = await repo.list_page("a", limit=100, offset=100)
        assert total == count == 106
        assert len(first) == 100 and len(last) == 6
        assert len({p["pool_id"] for p in first + last}) == 106
        assert {p["owner_id"] for p in first + last} == {"a"}
        assert {p["owner_type"] for p in first + last} == {"organization", "user"}
        assert all(p["is_active"] and "metadata" not in p for p in first + last)
        assert gpu_types == {"A100": 80}
        assert await repo.list_page("a", limit=20, offset=120) == ([], 106, {})

        rows, total, _ = await repo.list_page("a", limit=10, offset=100, search="a100")
        assert len(rows) == 5 and total == 105
        rows, total, _ = await repo.list_page("a", limit=10, offset=0, search="WEST_1%")
        assert [row["pool_name"] for row in rows] == ["west_1%"]
        assert total == 1
        rows, total, _ = await repo.list_page(
            "a", limit=10, offset=0, search="00000000-0000-4000-8000-000000000106"
        )
        assert [row["pool_name"] for row in rows] == ["west_1%"]
        assert total == 1
        assert await repo.list_page("a", limit=10, offset=0, search="other") == ([], 0, {})
