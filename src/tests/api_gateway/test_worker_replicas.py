"""Exercise the real gateway and inventory SQL against connection-local tables."""

import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from api_gateway.policy.replicas import worker_replicas
from common.replica_routing import replica_cluster, routing
from orchestration.api import xds
from orchestration.repositories import model_deployment_repo as deployments
from orchestration.repositories.inventory_repo import InventoryRepository
from orchestration.scheduling.autoscaler import _find_oldest_replica


@pytest.mark.asyncio
async def test_default_and_external_paths_do_no_inventory_io(monkeypatch):
    db = AsyncMock()
    d = {"engine": "vllm", "pool_id": "pool", "inference_token": "token"}
    monkeypatch.setattr(routing, "worker_routing", "default")
    assert await worker_replicas(db, d) is None
    monkeypatch.setattr(routing, "worker_routing", "prefix")
    assert await worker_replicas(db, {**d, "inference_token": None}) is None
    assert await worker_replicas(db, {**d, "engine": "openai"}) is None
    db.execute.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL")
async def test_authorized_membership_with_encryption_and_health(monkeypatch):
    monkeypatch.setattr(routing, "worker_routing", "prefix")
    monkeypatch.setattr(deployments, "_fernet", Fernet(Fernet.generate_key()))
    url = os.environ["TEST_DATABASE_URL"].replace("postgresql://", "postgresql+asyncpg://")
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            raw = (await conn.get_raw_connection()).driver_connection
            await raw.execute("""
                CREATE TEMP TABLE model_deployments (
                    deployment_id uuid PRIMARY KEY, model_id uuid, pool_id uuid,
                    replicas int, gpu_per_replica int, state text, engine text,
                    configuration jsonb, endpoint text, model_name text, owner_id text,
                    org_id text, policies jsonb, inference_model text, model_type text,
                    target_pool_id uuid, target_node_id uuid, node_ids uuid[],
                    auto_replica_enabled bool, tokens_per_second_threshold float,
                    created_at timestamptz DEFAULT now()
                );
                CREATE TEMP TABLE compute_inventory (
                    id uuid PRIMARY KEY, pool_id uuid, advertise_url text, expose_url text,
                    state text DEFAULT 'ready', health_score int DEFAULT 100,
                    last_heartbeat timestamptz DEFAULT now(), metadata jsonb
                );
            """)
            migration = (Path(__file__).parents[2] / "infra/schema/migrations"
                         / "20261231_worker_replica_parent.sql").read_text()
            await raw.execute(migration)
            await raw.execute(migration)
            pool = SimpleNamespace(acquire=lambda: nullcontext(raw))
            repo = deployments.ModelDeploymentRepository(pool, event_bus=None)
            pool_id, parent_id = uuid4(), uuid4()
            parent = {
                "pool_id": str(pool_id), "id": parent_id, "org_id": "tenant",
                "engine": "vllm", "inference_token": "worker-token",
            }

            async def add(name, *, linked=True, org="tenant", model="m"):
                did = parent_id if name == "parent" else uuid4()
                node = uuid4()
                await raw.execute(
                    "INSERT INTO compute_inventory (id, pool_id, advertise_url) VALUES ($1,$2,$3)",
                    node, pool_id, f"http://{name}.test:8080",
                )
                await repo.create(
                    deployment_id=did, model_id=None, pool_id=pool_id, replicas=1,
                    gpu_per_replica=1, state="RUNNING", engine="vllm", org_id=org,
                    target_node_id=node, inference_model=model, model_name=name,
                    auto_replica_parent_id=parent_id if linked else None,
                    configuration={"auto_replica_parent_id": str(parent_id)},
                )
                return did, node

            await add("parent", linked=False)
            child, node = await add("child")
            assert (await _find_oldest_replica(pool, parent_id))["deployment_id"] == child
            await add("unrelated", linked=False)
            await add("other-org", org="other")
            await add("other-model", model="another")
            for name, assignment in (
                ("unhealthy", "health_score = 10"),
                ("stale", "last_heartbeat = now() - INTERVAL '1 hour'"),
                ("terminating", """metadata = '{"terminating":true}'"""),
            ):
                _, invalid_node = await add(name)
                await raw.execute(f"UPDATE compute_inventory SET {assignment} WHERE id = $1", invalid_node)

            async with AsyncSession(conn) as db:
                targets = await worker_replicas(db, parent)
                assert [t["id"] for t in targets] == [str(parent_id), str(child)]
                assert targets[1]["endpoint"] == "http://child.test:8080"
                assert await worker_replicas(db, {**parent, "org_id": "other"}) == []
                assert await worker_replicas(db, {**parent, "pool_id": str(uuid4())}) == []

            monkeypatch.setattr(xds._deps, "inventory_repo", InventoryRepository(pool))
            resources = await xds.build_resources()
            cluster = resources["clusters"][replica_cluster(str(child), str(node))]
            endpoints = cluster["load_assignment"]["endpoints"][0]["lb_endpoints"]
            assert len(endpoints) == 1
            assert endpoints[0]["endpoint"]["address"]["socket_address"]["address"] == "child.test"
    finally:
        await engine.dispose()
