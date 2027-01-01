"""Direct routes must respect a stop even while the upstream server is healthy."""

import os
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from api_gateway.policy.engine import PolicyEngine, auth_service


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["sandbox", "bound", "organization"])
async def test_direct_route_rechecks_access_without_repeating_password_work(mode, monkeypatch):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires TEST_DATABASE_URL")
    database = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://"))
    engine = PolicyEngine()
    sandbox = mode == "sandbox"
    token = "sandbox:site:user" if sandbox else "local-test"
    verify = Mock(return_value=True)
    monkeypatch.setattr(auth_service, "verify_password", verify)
    deployment_id = uuid4()
    try:
        async with database.begin() as conn:
            await conn.execute(text("SET LOCAL search_path TO pg_temp"))
            for table in ("organizations", "model_deployments", "compute_pools", "policies", "api_keys"):
                await conn.execute(text(
                    f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS)"
                ))
            await conn.execute(text("INSERT INTO organizations (id, name) VALUES ('site', 'Site')"))
            await conn.execute(text("""
                INSERT INTO model_deployments
                    (deployment_id, model_name, org_id, state, replicas, gpu_per_replica, endpoint)
                VALUES (:id, 'chat', 'site', 'RUNNING', 1, 0, 'https://one.example')
            """), {"id": deployment_id})
            await conn.execute(text("""
                INSERT INTO api_keys
                    (id, name, org_id, deployment_id, is_active, prefix, key_hash)
                VALUES ('key', 'test', 'site', :binding, true, 'local-...', 'placeholder')
            """), {"binding": deployment_id if mode == "bound" else None})

            async def resolve(task="inference"):
                async with AsyncSession(bind=conn) as db:
                    return await engine.resolve_context(db, token, "chat", model_type=task, sandbox=sandbox)

            first = await resolve()
            assert first["valid"] and (await resolve()) is first
            assert verify.call_count == (0 if sandbox else 1)
            assert not (await resolve("rerank"))["valid"]
            await conn.execute(text("UPDATE model_deployments SET model_type='rerank'"))
            assert not (await resolve())["valid"]
            assert (await resolve("rerank"))["deployment"]["model_type"] == "rerank"
            await conn.execute(text("UPDATE model_deployments SET model_type='inference'"))
            await conn.execute(text("""
                UPDATE model_deployments
                SET updated_at = updated_at + interval '1 second', endpoint = 'https://two.example'
            """))
            assert (await resolve())["deployment"]["endpoint"] == "https://two.example"

            await conn.execute(text("UPDATE model_deployments SET state='TERMINATED'"))
            assert not (await resolve())["valid"]
            await conn.execute(text("UPDATE model_deployments SET state='RUNNING'"))
            assert (await resolve())["valid"]
            if not sandbox:
                await conn.execute(text("UPDATE api_keys SET is_active=false"))
                assert not (await resolve())["valid"]
            else:
                await conn.execute(text("DELETE FROM model_deployments"))
                assert not (await resolve())["valid"]
    finally:
        await database.dispose()
