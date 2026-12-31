"""Upgrade existing enum-based compute rows using a throwaway PostgreSQL database."""
from contextlib import AsyncExitStack
import os
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio

from cli import init


TABLES = ("provider_resources", "compute_pools", "compute_inventory")
MIGRATION = "20261230_compute_provider_ids.sql"


async def _insert(conn, provider):
    resource_id = await conn.fetchval(
        """INSERT INTO provider_resources
            (provider, provider_resource_id, vcpu, ram_gb, region, pricing_model)
            VALUES ($1, 'resource-1', 4, 16, 'local', 'fixed') RETURNING id""", provider,
    )
    pool_id = await conn.fetchval(
        """INSERT INTO compute_pools
            (provider, pool_name, owner_type, owner_id, scheduling_policy)
            VALUES ($1, $2, 'system', 'operator', '{}') RETURNING id""", provider, f"pool-{provider}",
    )
    node_id = await conn.fetchval(
        """INSERT INTO compute_inventory
            (provider, provider_instance_id, provider_resource_id, pool_id, state)
            VALUES ($1, 'node-1', $2, $3, 'ready') RETURNING id""", provider, resource_id, pool_id,
    )
    return provider, resource_id, pool_id, node_id


async def _verify(conn, expected):
    rows = await conn.fetch(
        """SELECT n.provider, r.id, p.id, n.id FROM compute_inventory n
           JOIN provider_resources r ON r.id=n.provider_resource_id AND r.provider=n.provider
           JOIN compute_pools p ON p.id=n.pool_id AND p.provider=n.provider"""
    )
    assert {tuple(row) for row in rows} == set(expected)
    types = await conn.fetch(
        """SELECT table_name, udt_name FROM information_schema.columns
           WHERE table_schema='public' AND column_name='provider' AND table_name=ANY($1)""", TABLES,
    )
    assert dict(types) == dict.fromkeys(TABLES, "text")
    with pytest.raises(asyncpg.UniqueViolationError):
        await _insert(conn, expected[0][0])
    for table in TABLES:
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(f"UPDATE {table} SET provider='invalid ID' WHERE provider=$1", expected[0][0])


@pytest_asyncio.fixture
async def database():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL test server with CREATEDB")
    name = f"compute_upgrade_{uuid4().hex}"
    async with AsyncExitStack() as cleanup:
        admin = await asyncpg.connect(dsn)
        cleanup.push_async_callback(admin.close)
        await admin.execute(f'CREATE DATABASE "{name}"')
        cleanup.push_async_callback(admin.execute, f'DROP DATABASE "{name}"')
        conn = await asyncpg.connect(dsn, database=name)
        cleanup.push_async_callback(conn.close)
        assert await conn.fetchval("SELECT current_database()") == name
        yield conn


@pytest.mark.asyncio
async def test_compute_provider_upgrade(database):
    conn = database
    await conn.execute((init.SCHEMA_DIR / "global_schema.sql").read_text())
    # Restore enum columns without a second copy of the full schema or
    # requiring Git history on the test runner.
    for table in TABLES:
        await conn.execute(
            f"ALTER TABLE {table} DROP CONSTRAINT {table}_provider_check, "
            "ALTER COLUMN provider TYPE provider_type USING provider::provider_type"
        )
    providers = await conn.fetchval("SELECT enum_range(NULL::provider_type)")
    expected = [await _insert(conn, provider) for provider in providers]
    migration = (init.MIGRATIONS_DIR / MIGRATION).read_text()
    async with conn.transaction():
        await conn.execute(migration)
    await conn.reload_schema_state()
    await _verify(conn, expected)
    expected.append(await _insert(conn, "custom-edge_7"))
    async with conn.transaction():
        await conn.execute(migration)
    await _verify(conn, expected)
