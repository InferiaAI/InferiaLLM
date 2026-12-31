"""Real-DB integration test for DELETE /deployment/pool/{id} cascade.

The fake-conn unit test (test_delete_pool_rest.py) asserts the SQL *shape*;
this one runs against a real Postgres to prove the cascade actually:
  * hard-deletes every deployment in the pool,
  * removes dependent inference_logs,
  * removes deployment-specific policies and retains revoked keys,
  * soft-deletes the pool row.

delete_pool_rest connects via the module-level POSTGRES_DSN (not app.state),
so we patch that to the test DSN and stub the audit/org lookups (which also
open their own connections).

Run with:
    TEST_DATABASE_URL=postgresql://inferia:inferia@localhost:5544/inferia_test \\
    python -m pytest .../tests/test_delete_pool_cascade_db.py
"""
from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport

from orchestration.models.model_deployment import (
    deployment_server,
)

pytestmark = pytest.mark.asyncio

_DSN = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://inferia:inferia@localhost:5432/inferia_test",
)


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(dsn=_DSN, min_size=1, max_size=4)
    yield p
    await p.close()


async def _seed(pool, *, with_node=False):
    """Seed org + active pool + one RUNNING deployment + one dependent row in
    policies / api_keys / inference_logs. Return (pool_id, deploy_id, org_id).

    ``with_node=True`` also seeds a live ``compute_inventory`` row so the pool
    is NOT empty — the delete then defers the hard-delete to the per-node
    reconciler finalizer (pool stays 'terminating'). Without a node the pool is
    empty and the delete path finalizes (hard-deletes) it immediately."""
    org_id = str(uuid4())
    pool_id = uuid4()
    deploy_id = uuid4()
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO organizations(id, name) VALUES($1,$2) ON CONFLICT DO NOTHING",
            org_id, f"o-{org_id}",
        )
        await c.execute(
            """INSERT INTO compute_pools(
                   id, pool_name, owner_type, owner_id, provider, pool_type,
                   allowed_gpu_types, max_cost_per_hour, scheduling_policy,
                   provider_pool_id, is_active, lifecycle_state, gpu_count,
                   metadata)
               VALUES($1,$2,'organization',$3::text,'aws','cluster',
                      ARRAY['none'],0,'{}',$4,true,'running',1,'{}'::jsonb)""",
            pool_id, f"p-{pool_id}", org_id, f"placeholder:{pool_id}",
        )
        await c.execute(
            """INSERT INTO model_deployments(
                   deployment_id, model_name, replicas, gpu_per_replica,
                   pool_id, target_pool_id, state, org_id)
               VALUES($1,$2,1,1,$3,$3,'RUNNING',$4)""",
            deploy_id, f"m-{deploy_id}", pool_id, org_id,
        )
        # Dependent rows that lack ON DELETE behavior.
        await c.execute(
            "INSERT INTO inference_logs(id, deployment_id, user_id, model) "
            "VALUES($1,$2,'u','m')",
            f"log-{deploy_id}", deploy_id,
        )
        await c.execute(
            "INSERT INTO policies(id, policy_type, config_json, org_id, deployment_id) "
            "VALUES($1,'rate_limit','{}'::json,$2,$3)",
            f"pol-{deploy_id}", org_id, deploy_id,
        )
        await c.execute(
            "INSERT INTO api_keys(id, name, key_hash, prefix, org_id, deployment_id, is_active) "
            "VALUES($1,'k',$2,$3,$4,$5,true)",
            f"ak-{deploy_id}", f"hash-{deploy_id}", f"pre{str(deploy_id)[:6]}",
            org_id, deploy_id,
        )
        if with_node:
            await c.execute(
                """INSERT INTO compute_inventory(
                       id, pool_id, provider, provider_instance_id, hostname,
                       node_name, agent_kind, gpu_total, gpu_allocated,
                       vcpu_total, vcpu_allocated, ram_gb_total,
                       ram_gb_allocated, state, metadata)
                   VALUES($1,$2,'aws',$3,'h',$4,'worker',1,0,0,0,0,0,
                          'ready','{}'::jsonb)""",
                uuid4(), pool_id, str(uuid4()), f"node-{pool_id}",
            )
    return pool_id, deploy_id, org_id


async def test_direct_delete_handles_only_the_scoped_grants_and_rolls_back(pool):
    """Exercise the database path independently of the REST cleanup SQL."""
    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            target, sibling, org = uuid4(), uuid4(), str(uuid4())
            await conn.execute("INSERT INTO organizations(id, name) VALUES ($1, $1)", org)
            for deployment_id in (target, sibling):
                await conn.execute(
                    "INSERT INTO model_deployments(deployment_id, model_name, replicas, "
                    "gpu_per_replica, state, org_id) VALUES ($1, 'm', 1, 0, 'STOPPED', $2)",
                    deployment_id, org,
                )
            for scope in (target, sibling, None):
                grant = f"{org}-{scope}"
                await conn.execute(
                    "INSERT INTO api_keys(id, name, key_hash, prefix, org_id, deployment_id, is_active) "
                    "VALUES ($1, 'k', $1, 'pre', $2, $3, true)", grant, org, scope,
                )
                await conn.execute(
                    "INSERT INTO policies(id, policy_type, config_json, org_id, deployment_id) "
                    "VALUES ($1, 'rate_limit', '{}', $2, $3)", grant, org, scope,
                )

            savepoint = conn.transaction()
            await savepoint.start()
            await conn.execute("DELETE FROM model_deployments WHERE deployment_id=$1", target)
            assert await conn.fetchval(
                "SELECT count(*) FROM policies WHERE org_id=$1", org
            ) == 2
            assert await conn.fetchval(
                "SELECT count(*) FROM api_keys WHERE org_id=$1 AND is_active", org
            ) == 2
            for scope in (sibling, None):
                assert await conn.fetchval(
                    "SELECT k.is_active AND k.deployment_id IS NOT DISTINCT FROM $2::uuid "
                    "AND p.deployment_id IS NOT DISTINCT FROM $2::uuid "
                    "FROM api_keys k JOIN policies p ON p.id = k.id WHERE k.id = $1",
                    f"{org}-{scope}", scope,
                )
            await savepoint.rollback()
            assert await conn.fetchval(
                "SELECT k.is_active AND k.retired_deployment_id IS NULL "
                "FROM api_keys k JOIN policies p ON k.deployment_id=p.deployment_id "
                "WHERE k.deployment_id=$1", target,
            )
        finally:
            await tx.rollback()


async def test_worker_pool_requires_detaching_hosts_before_deletion(pool):
    pool_id, deploy_id, org_id = await _seed(pool, with_node=True)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE compute_pools SET provider='worker' WHERE id=$1", pool_id)
        await conn.execute("UPDATE compute_inventory SET provider='worker' WHERE pool_id=$1", pool_id)
    app = FastAPI()
    app.include_router(deployment_server.router)
    with patch.object(deployment_server, "POSTGRES_DSN", _DSN), \
         patch.object(deployment_server, "log_audit_event", AsyncMock()), \
         patch.object(deployment_server, "_lookup_org_id", AsyncMock(return_value=None)):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
            headers={"X-Organization-ID": org_id},
        ) as client:
            path = f"/deployment/pool/{pool_id}"
            response = await client.delete(path)
            assert response.status_code == 409
            assert await pool.fetchval(
                "SELECT is_active FROM api_keys WHERE deployment_id=$1", deploy_id,
            )
            await pool.execute("UPDATE compute_inventory SET state='terminated' WHERE pool_id=$1", pool_id)
            assert (await client.delete(path)).status_code == 202
            assert not await pool.fetchval("SELECT id FROM compute_pools WHERE id=$1", pool_id)


async def test_delete_pool_cascades_to_deployments(pool):
    # A pool WITH a live node: the delete defers the hard-delete to the
    # per-node reconciler finalizer, so the pool stays soft-deleted
    # ('terminating') after this request.
    pool_id, deploy_id, org_id = await _seed(pool, with_node=True)

    app = FastAPI()
    app.include_router(deployment_server.router)

    with patch.object(deployment_server, "POSTGRES_DSN", _DSN), \
         patch.object(deployment_server, "log_audit_event", AsyncMock()), \
         patch.object(deployment_server, "_lookup_org_id",
                      AsyncMock(return_value=None)):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/deployment/pool/{pool_id}",
                headers={"X-Organization-ID": org_id},
            )

    assert resp.status_code == 202, resp.text

    async with pool.acquire() as c:
        # Deployment row is GONE.
        assert await c.fetchval(
            "SELECT count(*) FROM model_deployments WHERE deployment_id=$1",
            deploy_id,
        ) == 0
        # inference_logs row removed.
        assert await c.fetchval(
            "SELECT count(*) FROM inference_logs WHERE deployment_id=$1",
            deploy_id,
        ) == 0
        # The deployment's policy is gone, and its key survives only for audit.
        assert await c.fetchval(
            "SELECT count(*) FROM policies WHERE id=$1", f"pol-{deploy_id}",
        ) == 0
        key = await c.fetchrow(
            "SELECT deployment_id, is_active, retired_deployment_id FROM api_keys WHERE id=$1",
            f"ak-{deploy_id}",
        )
        assert key and tuple(key) == (None, False, deploy_id)
        # Pool soft-deleted to the NON-FINAL 'terminating' state (NOT
        # 'terminated'): the EC2 destroys are async, so the pool row must
        # outlive the delete request. The reconciler's PHASE-2 finalizer
        # hard-deletes the row once the last node is purged. Keying off
        # 'terminating' (vs the final 'terminated') is what lets the finalizer
        # distinguish "delete in flight" from "delete already finished".
        row = await c.fetchrow(
            "SELECT is_active, lifecycle_state FROM compute_pools WHERE id=$1",
            pool_id,
        )
        assert row["is_active"] is False
        assert row["lifecycle_state"] == "terminating"


async def test_delete_empty_pool_hard_deletes_and_frees_name(pool):
    """An empty pool (zero live compute_inventory rows) deleted via the REST
    path must be HARD-deleted in the same request — not left stuck
    'terminating' forever. The reconciler's per-node finalizer never fires for
    a pool with no nodes to tear down, so the delete path itself finalizes.

    Asserts: the compute_pools row is GONE (not soft-deleted residue), the
    pool-scoped residue (node_provisioning_events + worker_bootstrap_tokens) is
    gone, and a same-name pool (same owner) can be re-created — i.e. the
    UNIQUE(pool_name, owner_type, owner_id) was actually freed."""
    # No node → empty pool → finalize-at-delete fires.
    pool_id, deploy_id, org_id = await _seed(pool, with_node=False)
    # Seed pool-scoped residue the finalizer must also purge.
    async with pool.acquire() as c:
        pool_name = await c.fetchval(
            "SELECT pool_name FROM compute_pools WHERE id=$1", pool_id,
        )
        await c.execute(
            "INSERT INTO node_provisioning_events(pool_id, phase, status, message) "
            "VALUES($1,'preflight','running','pool-only')",
            pool_id,
        )
        await c.execute(
            "INSERT INTO worker_bootstrap_tokens(id, token_hash, pool_id, org_id, "
            "expires_at) VALUES($1,$2,$3,$4, now() + interval '1 hour')",
            uuid4(), f"hash-{pool_id}", pool_id, org_id,
        )

    app = FastAPI()
    app.include_router(deployment_server.router)
    with patch.object(deployment_server, "POSTGRES_DSN", _DSN), \
         patch.object(deployment_server, "log_audit_event", AsyncMock()), \
         patch.object(deployment_server, "_lookup_org_id",
                      AsyncMock(return_value=None)):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/deployment/pool/{pool_id}",
                headers={"X-Organization-ID": org_id},
            )
    assert resp.status_code == 202, resp.text

    new_pool_id = None
    try:
        async with pool.acquire() as c:
            # The compute_pools row is GONE (hard-deleted, not soft residue).
            assert await c.fetchval(
                "SELECT count(*) FROM compute_pools WHERE id=$1", pool_id,
            ) == 0
            # The deployment cascaded away (DELETE FROM model_deployments).
            assert await c.fetchval(
                "SELECT count(*) FROM model_deployments WHERE deployment_id=$1",
                deploy_id,
            ) == 0
            # Pool-scoped residue purged by the finalizer.
            assert await c.fetchval(
                "SELECT count(*) FROM node_provisioning_events WHERE pool_id=$1",
                pool_id,
            ) == 0
            assert await c.fetchval(
                "SELECT count(*) FROM worker_bootstrap_tokens WHERE pool_id=$1",
                pool_id,
            ) == 0
            # The UNIQUE(pool_name, owner_type, owner_id) is freed: a same-name
            # pool (same owner) re-creates without a unique violation.
            new_pool_id = uuid4()
            await c.execute(
                """INSERT INTO compute_pools(
                       id, pool_name, owner_type, owner_id, provider, pool_type,
                       allowed_gpu_types, max_cost_per_hour, scheduling_policy,
                       provider_pool_id, is_active, lifecycle_state, gpu_count,
                       metadata)
                   VALUES($1,$2,'organization',$3::text,'aws','cluster',
                          ARRAY['none'],0,'{}',$4,true,'running',1,'{}'::jsonb)""",
                new_pool_id, pool_name, org_id, f"placeholder:{new_pool_id}",
            )
            assert await c.fetchval(
                "SELECT count(*) FROM compute_pools WHERE id=$1", new_pool_id,
            ) == 1
    finally:
        async with pool.acquire() as c:
            if new_pool_id is not None:
                await c.execute(
                    "DELETE FROM compute_pools WHERE id=$1", new_pool_id,
                )
            # Remove any residual dependents before deleting the test org.
            await c.execute("DELETE FROM policies WHERE id=$1", f"pol-{deploy_id}")
            await c.execute("DELETE FROM api_keys WHERE id=$1", f"ak-{deploy_id}")
            await c.execute("DELETE FROM organizations WHERE id=$1", org_id)


async def test_delete_pool_404_when_already_deleted(pool):
    """Soft-deleted (is_active=FALSE) pool → 404 (idempotent)."""
    pool_id, _, org_id = await _seed(pool)
    async with pool.acquire() as c:
        await c.execute(
            "UPDATE compute_pools SET is_active=FALSE WHERE id=$1", pool_id,
        )

    app = FastAPI()
    app.include_router(deployment_server.router)
    with patch.object(deployment_server, "POSTGRES_DSN", _DSN), \
         patch.object(deployment_server, "log_audit_event", AsyncMock()), \
         patch.object(deployment_server, "_lookup_org_id",
                      AsyncMock(return_value=None)):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.delete(
                f"/deployment/pool/{pool_id}",
                headers={"X-Organization-ID": org_id},
            )
    assert resp.status_code == 404
