"""Integration tests for the pool-first /deploy endpoint (T7).

These tests spin up an isolated FastAPI app with the deployment_server router,
set app.state.pool to a real asyncpg pool against inferia_test, and mock
app.state.worker_controller.  All DB state is seeded fresh per test (unique
UUIDs).

Run with:
    TEST_DATABASE_URL=postgresql://inferia:inferia@172.18.0.3:5432/inferia_test \\
    PYTHONPATH=src \\
    python -m pytest \\
      src/tests/orchestration/model_deployment/test_deploy_endpoint_pool_first.py -v
"""
from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4, UUID

import asyncpg
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport

from orchestration.models.model_deployment import (
    deployment_server,
)
from orchestration.workers.worker_controller.controller import (
    WorkerController,
)

pytestmark = pytest.mark.asyncio

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_DSN = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql://inferia:inferia@localhost:5432/inferia_test",
)


@pytest_asyncio.fixture
async def db_pool():
    """Real asyncpg pool connected to the test database."""
    p = await asyncpg.create_pool(dsn=_DSN, min_size=1, max_size=4)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def app_and_pool(db_pool):
    """Isolated FastAPI app with the deployment router mounted."""
    app = FastAPI()
    app.state.pool = db_pool
    app.state.worker_controller = AsyncMock(spec=WorkerController)
    app.state.event_bus = None
    app.include_router(deployment_server.router)
    yield app, db_pool


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------

async def _seed_pool(
    pool,
    *,
    gpu_count: int = 4,
    max_nodes: int | None = None,
    provider: str = "aws",
    lifecycle_state: str = "running",
    metadata: dict | None = None,
    instance_type: str = "g6.xlarge",  # must be a real catalog type for AWS
    region: str = "us-east-1",
) -> UUID:
    """Insert a compute_pool row, return its UUID.

    For AWS, allowed_gpu_types[0] must be a real EC2 instance type that the
    instance catalog knows (g6.xlarge -> normal_gpu), and region_constraint
    must be set, or _build_provisioning_spec fails the deploy with 422.
    """
    org_id = uuid4()
    pool_id = uuid4()
    meta_json = json.dumps(metadata or {})
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO organizations(id, name) VALUES($1, $2) ON CONFLICT DO NOTHING",
            str(org_id), f"o-{org_id}",
        )
        await c.execute(
            """INSERT INTO compute_pools(
                   id, pool_name, owner_type, owner_id, provider, pool_type,
                   allowed_gpu_types, max_cost_per_hour, scheduling_policy,
                   provider_pool_id, is_active, lifecycle_state, gpu_count,
                   max_nodes, metadata, region_constraint
               )
               VALUES ($1, $2, 'organization', $3::text, $4, 'cluster',
                       ARRAY[$10], 0, '{}', $5, true, $6, $7, $8, $9::jsonb,
                       ARRAY[$11])""",
            pool_id, f"p-{pool_id}", str(org_id), provider,
            f"placeholder:{pool_id}", lifecycle_state, gpu_count, max_nodes,
            meta_json, instance_type, region,
        )
    return pool_id


async def _pool_org(pool, pool_id: UUID) -> str:
    """The org that owns the seeded pool; deploys must come from it."""
    async with pool.acquire() as c:
        return await c.fetchval("SELECT owner_id FROM compute_pools WHERE id=$1", pool_id)


def _org_header(org_id: str) -> dict:
    return {"X-Organization-ID": org_id}


async def _seed_node(
    pool,
    pool_id: UUID,
    *,
    gpu_total: int = 4,
    gpu_allocated: int = 0,
    state: str = "ready",
) -> UUID:
    """Insert a compute_inventory row, return its UUID."""
    node_id = uuid4()
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO compute_inventory(
                   id, pool_id, provider, provider_instance_id, hostname,
                   node_name, agent_kind, gpu_total, gpu_allocated,
                   vcpu_total, vcpu_allocated, ram_gb_total, ram_gb_allocated,
                   state
               )
               VALUES ($1, $2, 'aws', $3, 'h', $4, 'worker',
                       $5, $6, 0, 0, 0, 0, $7)""",
            node_id, pool_id, f"p-{node_id}", f"n-{node_id}",
            gpu_total, gpu_allocated, state,
        )
    return node_id


async def _seed_ready_node(
    pool,
    pool_id: UUID,
    *,
    gpu_total: int = 4,
    gpu_allocated: int = 0,
) -> UUID:
    """Alias of _seed_node with state='ready' for clarity."""
    return await _seed_node(pool, pool_id, gpu_total=gpu_total,
                            gpu_allocated=gpu_allocated, state="ready")


def _deploy_payload(pool_id: UUID, *, gpu_per_replica: int = 1) -> dict:
    return {
        "model_name": "test-model",
        "model_version": "v1",
        "replicas": 1,
        "gpu_per_replica": gpu_per_replica,
        "pool_id": str(pool_id),
        "engine": "vllm",
        # ami_id is required for vLLM deployments.
        "ami_id": "ami-0123456789abcdef0",
        # model_name doubles as artifact_uri fallback; provide explicit
        # configuration.artifact_uri so the spec helper can resolve it.
        "configuration": {"artifact_uri": "hf://test-model"},
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

async def test_deploy_to_empty_pool_returns_pending_node(app_and_pool):
    """ColdStart path: empty pool => PENDING_NODE + one provisioning job + one placeholder."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/deployment/deploy", json=_deploy_payload(pool_id), headers=_org_header(org_id))

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["state"] == "PENDING_NODE"
    assert "target_node_id" in body
    deploy_id = UUID(body["deployment_id"])
    node_id = UUID(body["target_node_id"])

    async with pool.acquire() as c:
        deploy_row = await c.fetchrow(
            "SELECT state, target_pool_id, target_node_id FROM model_deployments "
            "WHERE deployment_id=$1",
            deploy_id,
        )
        assert deploy_row["state"] == "PENDING_NODE"
        assert deploy_row["target_pool_id"] == pool_id
        assert deploy_row["target_node_id"] == node_id

        job_count = await c.fetchval(
            "SELECT COUNT(*) FROM provisioning_jobs WHERE pool_id=$1", pool_id,
        )
        assert job_count == 1, "expected exactly one ProvisioningJob"

        inv_count = await c.fetchval(
            "SELECT COUNT(*) FROM compute_inventory WHERE pool_id=$1 AND state='provisioning'",
            pool_id,
        )
        assert inv_count == 1, "expected exactly one placeholder node"


@pytest.mark.parametrize("task", ["inference", "rerank"])
async def test_deploy_to_warm_pool_returns_running(app_and_pool, task):
    """BindToReady path: pool with ready node => the model loads on the worker
    (status=ok) and the deploy is promoted to RUNNING, GPU allocated,
    load_model called. Previously this returned DEPLOYING and never promoted —
    a successful warm load stayed DEPLOYING forever."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)
    node_id = await _seed_node(pool, pool_id, gpu_total=4, gpu_allocated=0)

    # Worker reports the model loaded successfully.
    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="",
        endpoint_url="http://127.0.0.1:9000",
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/deployment/deploy",
            json={**_deploy_payload(pool_id, gpu_per_replica=2), "model_type": task},
            headers=_org_header(org_id),
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "RUNNING"
    assert UUID(body["target_node_id"]) == node_id

    async with pool.acquire() as c:
        inv_row = await c.fetchrow(
            "SELECT gpu_allocated FROM compute_inventory WHERE id=$1", node_id,
        )
        assert inv_row["gpu_allocated"] == 2

    controller = app.state.worker_controller
    controller.load_model.assert_awaited_once()
    call_kwargs = controller.load_model.await_args.kwargs
    assert "spec" in call_kwargs
    assert call_kwargs["spec"]["deployment_id"]  # non-empty
    assert call_kwargs["spec"]["model"]["artifact_uri"]  # non-empty
    if task == "rerank":
        assert call_kwargs["spec"]["config"]["model_type"] == "rerank"
        assert call_kwargs["spec"]["config"]["enable_prefix_caching"] is False


@pytest.mark.parametrize("load_status", ["ok", "failed"])
async def test_terminate_during_warm_load_is_not_overwritten(app_and_pool, load_status):
    """A terminate that lands while the warm path is loading the model keeps the
    deploy TERMINATED, and the GPU terminate released is not released again
    (another deploy holds 2 GPUs on the same node)."""
    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )

    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    node_id = await _seed_node(pool, pool_id, gpu_total=4, gpu_allocated=2)
    async with pool.acquire() as c:
        org_id = await c.fetchval(
            "SELECT owner_id FROM compute_pools WHERE id=$1", pool_id,
        )

    async def terminate_lands(*, node_id, spec):
        async with pool.acquire() as c:
            await c.execute(
                "UPDATE model_deployments SET state='TERMINATED' "
                "WHERE deployment_id=$1",
                UUID(spec["deployment_id"]),
            )
            await c.execute(
                "UPDATE compute_inventory SET gpu_allocated = gpu_allocated - 1 "
                "WHERE id=$1",
                UUID(node_id),
            )
        return CommandResultBody(
            in_reply_to="x", status=load_status, detail="",
            endpoint_url="http://127.0.0.1:9000",
        )

    controller = app.state.worker_controller
    controller.load_model.side_effect = terminate_lands

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/deployment/deploy",
            json=_deploy_payload(pool_id),
            headers={"X-Organization-ID": org_id},
        )

    async with pool.acquire() as c:
        state = await c.fetchval(
            "SELECT state FROM model_deployments WHERE target_pool_id=$1",
            pool_id,
        )
        gpu_allocated = await c.fetchval(
            "SELECT gpu_allocated FROM compute_inventory WHERE id=$1", node_id,
        )

    assert state == "TERMINATED"
    assert gpu_allocated == 2
    if load_status == "ok":
        controller.unload_model.assert_awaited_once()
    else:
        controller.unload_model.assert_not_awaited()


async def test_deploy_to_terminating_pool_returns_409(app_and_pool):
    """Deploying to a terminating pool must return 409."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool, lifecycle_state="terminating")
    org_id = await _pool_org(pool, pool_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/deployment/deploy", json=_deploy_payload(pool_id), headers=_org_header(org_id))

    assert resp.status_code == 409, resp.text


async def test_deploy_at_max_nodes_returns_503(app_and_pool):
    """PoolAtCapacity path: pool at max_nodes returns 503 with POOL_AT_CAPACITY body."""
    app, pool = app_and_pool
    # max_nodes=1, node fully allocated so no free slot; adding another node blocked.
    pool_id = await _seed_pool(pool, gpu_count=4, max_nodes=1)
    org_id = await _pool_org(pool, pool_id)
    await _seed_node(pool, pool_id, gpu_total=4, gpu_allocated=4)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/deployment/deploy", json=_deploy_payload(pool_id), headers=_org_header(org_id))

    assert resp.status_code == 503, resp.text
    assert resp.headers.get("retry-after") == "60"
    body = resp.json()
    assert body["error"] == "POOL_AT_CAPACITY"
    assert "current_nodes" in body
    assert "max_nodes" in body
    assert "deployment_id" in body


async def test_deploy_to_worker_pool_pending_no_provisioning_job(app_and_pool):
    """ColdStart with worker-pool metadata: PENDING_NODE returned, zero ProvisioningJobs."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool, metadata={"agent_kind": "worker"})
    org_id = await _pool_org(pool, pool_id)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/deployment/deploy", json=_deploy_payload(pool_id), headers=_org_header(org_id))

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["state"] == "PENDING_NODE"
    assert body.get("message") == "waiting for worker registration"
    assert body["target_node_id"] is None
    async with pool.acquire() as c:
        assert await c.fetchval(
            "SELECT count(*) FROM compute_inventory WHERE pool_id=$1", pool_id,
        ) == 0
        assert await c.fetchval(
            "SELECT count(*) FROM model_deployments WHERE target_pool_id=$1 "
            "AND target_node_id IS NULL AND state='PENDING_NODE'", pool_id,
        ) == 1

    async with pool.acquire() as c:
        job_count = await c.fetchval(
            "SELECT COUNT(*) FROM provisioning_jobs WHERE pool_id=$1", pool_id,
        )
    assert job_count == 0, "worker pool must NOT enqueue a ProvisioningJob"


async def test_deploy_duplicate_model_name_in_org_returns_409(app_and_pool):
    """Duplicate-name guard: same model_name + same org_id => 409 on second deploy."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool, gpu_count=4)
    await _seed_ready_node(pool, pool_id, gpu_total=4)
    org_id = await _pool_org(pool, pool_id)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # First deploy succeeds (DEPLOYING — warm node present)
        r1 = await client.post("/deployment/deploy", json={
            "model_name": "qwen3",
            "model_version": "1.0",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-0123456789abcdef0",
            "configuration": {"artifact_uri": "hf://qwen3"},
        }, headers=_org_header(org_id))
        assert r1.status_code == 200, r1.text

        # Second deploy with same model_name + same org => 409
        r2 = await client.post("/deployment/deploy", json={
            "model_name": "qwen3",
            "model_version": "1.0",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-0123456789abcdef0",
            "configuration": {"artifact_uri": "hf://qwen3"},
        }, headers=_org_header(org_id))
        assert r2.status_code == 409, r2.text
        assert "already exists" in r2.text


# ---------------------------------------------------------------------------
# Unit tests for _build_provisioning_spec (the AWS spec builder)
# ---------------------------------------------------------------------------

class _Decision:
    """Minimal stand-in for PoolPlacer.ColdStart."""
    def __init__(self, provider="aws", gpu_total_per_node=1):
        self.provider = provider
        self.gpu_total_per_node = gpu_total_per_node


async def test_build_provisioning_spec_derives_instance_class_and_region():
    """instance_class is catalog-derived (single source of truth); region
    comes from the pool's region_constraint."""
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": ["us-east-1"],
    }
    spec = await deployment_server._build_provisioning_spec(
        pool_row=pool_row, pool_meta={}, decision=_Decision(), org_id="org-1",
    )
    assert spec["provider"] == "aws"
    assert spec["instance_type"] == "g6.xlarge"
    assert spec["instance_class"] == "normal_gpu"  # catalog-derived
    assert spec["region"] == "us-east-1"
    assert spec["gpu_count"] == 1
    assert spec["root_volume_gb"] == 150  # GPU DLAMI needs >=75GB


async def test_build_provisioning_spec_unknown_instance_type_raises_422():
    from fastapi import HTTPException
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["totally-fake.42xlarge"],
        "provider_pool_id": "aws/totally-fake.42xlarge",
        "region_constraint": ["us-east-1"],
    }
    with pytest.raises(HTTPException) as exc:
        await deployment_server._build_provisioning_spec(
            pool_row=pool_row, pool_meta={}, decision=_Decision(), org_id="o",
        )
    assert exc.value.status_code == 422
    assert "catalog" in str(exc.value.detail).lower()


async def test_build_provisioning_spec_includes_pool_metadata_overrides():
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": ["us-west-2"],
    }
    meta = {
        "subnet_id": "subnet-abc",
        "security_group_ids": ["sg-123"],
        "iam_instance_profile": "arn:aws:iam::1:instance-profile/x",
        "root_volume_gb": 200,
    }
    spec = await deployment_server._build_provisioning_spec(
        pool_row=pool_row, pool_meta=meta, decision=_Decision(), org_id="o",
    )
    assert spec["subnet_id"] == "subnet-abc"
    assert spec["security_group_ids"] == ["sg-123"]
    assert spec["iam_instance_profile"].endswith("/x")
    assert spec["root_volume_gb"] == 200  # explicit override wins over GPU default


async def test_build_spec_aws_requires_region():
    """_build_provisioning_spec raises 422 when pool has no region at all.

    region_constraint=None + empty pool_meta means no account-wide fallback
    is available (that fallback was removed); must surface a clear 422 so
    the operator knows to set region_constraint at pool creation.
    """
    from fastapi import HTTPException

    decision = _Decision(provider="aws", gpu_total_per_node=1)

    # No region_constraint, no pool_meta.region — no fallback remains.
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": None,
    }
    with pytest.raises(HTTPException) as ei:
        await deployment_server._build_provisioning_spec(
            pool_row=pool_row, pool_meta={}, decision=decision, org_id=None
        )
    assert ei.value.status_code == 422
    assert "region" in str(ei.value.detail).lower()


async def test_build_spec_aws_requires_region_empty_list():
    """region_constraint=[] (empty list) is treated the same as None."""
    from fastapi import HTTPException

    decision = _Decision(provider="aws", gpu_total_per_node=1)
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": [],
    }
    with pytest.raises(HTTPException) as ei:
        await deployment_server._build_provisioning_spec(
            pool_row=pool_row, pool_meta={}, decision=decision, org_id=None
        )
    assert ei.value.status_code == 422
    assert "region" in str(ei.value.detail).lower()


async def test_build_spec_aws_falls_back_to_pool_meta_region():
    """pool_meta.region is used when region_constraint is absent."""
    decision = _Decision(provider="aws", gpu_total_per_node=1)
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": None,
    }
    spec = await deployment_server._build_provisioning_spec(
        pool_row=pool_row, pool_meta={"region": "eu-west-1"}, decision=decision, org_id="o"
    )
    assert spec["region"] == "eu-west-1"


# ---------------------------------------------------------------------------
# Tests for ami_id + hf_token_name (T5 provider-config-ux)
# ---------------------------------------------------------------------------


async def test_deploy_vllm_requires_ami_id(app_and_pool):
    """vLLM deploy without ami_id → 422 with 'ami_id' in the message."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    body = {
        "model_name": "vllm-model",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": "vllm",
        "org_id": org_id,
        # ami_id intentionally absent
        "configuration": {"artifact_uri": "hf://vllm-model"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    assert r.status_code == 422, r.text
    assert "ami_id" in r.text.lower()


async def test_deploy_vllm_with_ami_id_succeeds(app_and_pool):
    """vLLM deploy WITH ami_id proceeds past validation (PENDING_NODE on empty pool)."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    body = {
        "model_name": "vllm-model-ami",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": "vllm",
        "org_id": org_id,
        "ami_id": "ami-0123456789abcdef0",
        "configuration": {"artifact_uri": "hf://vllm-model-ami"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    # ColdStart path → 202 PENDING_NODE (ami_id validation passed)
    assert r.status_code == 202, r.text
    assert r.json()["state"] == "PENDING_NODE"


async def test_deploy_non_vllm_engine_no_ami_id_allowed(app_and_pool):
    """Non-vLLM engines (ollama) do not require ami_id."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    body = {
        "model_name": "ollama-model",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": "ollama",
        "org_id": org_id,
        # no ami_id — must be accepted for non-vLLM
        "configuration": {"artifact_uri": "ollama://llama3"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    # Any non-422 means we passed ami_id validation (real result may vary)
    assert r.status_code != 422, r.text


async def test_deploy_vllm_nosana_pool_no_ami_id_not_gated(app_and_pool, monkeypatch):
    """T4: the vLLM AMI requirement is AWS-only. A vLLM deploy to a nosana
    (DEPIN) pool with NO ami_id must NOT be rejected with 422 — it proceeds to
    a ColdStart PENDING_NODE and routes to the direct background helper instead
    of the AWS reconciler (zero provisioning_jobs)."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(
        pool, provider="nosana",
        # DEPIN pools advertise a GPU type the direct adapter understands;
        # _build_provisioning_spec doesn't catalog-validate non-AWS providers.
        instance_type="nosana-gpu", region="global",
    )
    org_id = await _pool_org(pool, pool_id)

    # Stub the background helper so the fire-and-forget task is a no-op (no real
    # Nosana adapter call); we only care that the deploy was NOT 422-gated.
    sched = AsyncMock(spec=deployment_server.provision_direct_node)
    monkeypatch.setattr(deployment_server, "provision_direct_node", sched)

    body = {
        "model_name": "vllm-nosana-noami",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": "vllm",
        "org_id": org_id,
        # ami_id intentionally absent — must be ACCEPTED for a non-AWS provider
        "configuration": {"artifact_uri": "hf://vllm-nosana"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    # NOT gated: ColdStart on an empty pool → 202 PENDING_NODE.
    assert r.status_code == 202, r.text
    assert r.json()["state"] == "PENDING_NODE"

    # Direct route: zero AWS reconciler jobs enqueued.
    async with pool.acquire() as c:
        job_count = await c.fetchval(
            "SELECT COUNT(*) FROM provisioning_jobs WHERE pool_id=$1", pool_id,
        )
    assert job_count == 0, "nosana pool must NOT enqueue a reconciler job"

    # The direct background helper was invoked with the deploy's identifiers.
    sched.assert_called_once()
    kw = sched.call_args.kwargs
    assert kw["provider"] == "nosana"
    assert kw["pool_meta"] is not None


@pytest.mark.parametrize("task", ["image_generation", "video_generation", "audio_generation"])
async def test_omni_approved_worker_release(app_and_pool, monkeypatch, tmp_path, task):
    from orchestration.recipes import approved
    from orchestration.workers.worker_controller.protocol import CommandResultBody

    app, pool = app_and_pool
    pool_id = await _seed_pool(pool, provider="on_prem")
    org_id = await _pool_org(pool, pool_id)
    await _seed_node(pool, pool_id)
    recipe = approved.ApprovedRecipe(
        id="media", name="Studio", engine="vllm-omni", provider="worker",
        pool_id=pool_id, source="release", revision="media-1", gpu_per_replica=1,
        model="org/media", model_type=task,
    )
    path = tmp_path / "recipes.json"
    path.write_text(approved.Catalog(version=1, recipes=[recipe]).model_dump_json())
    monkeypatch.setenv(approved.CATALOG_ENV, str(path))
    preflight = AsyncMock(return_value=deployment_server.PreflightResponse(ready=True, checks=[]))
    monkeypatch.setattr(deployment_server, "deployment_preflight", preflight)
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="", endpoint_url="http://127.0.0.1:9000",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/deployment/deploy-recipe",
            json={"pool_id": str(pool_id), "recipe_id": recipe.id, "digest": recipe.digest, "model_name": "studio"},
            headers=_org_header(org_id),
        )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "RUNNING"
    assert preflight.await_args.args[0].model_type == task
    assert preflight.await_args.args[0].revision is None
    spec = app.state.worker_controller.load_model.await_args.kwargs["spec"]
    assert spec["recipe"] == "vllm-omni"
    assert spec["model"]["artifact_uri"] == "hf://org/media"
    assert spec["config"]["model_type"] == task


@pytest.mark.parametrize("provider", ["worker", "aws"])
async def test_omni_refused_before_unconfigured_provisioning(app_and_pool, monkeypatch, provider):
    monkeypatch.delenv("INFERIA_IMAGE_VLLM_OMNI", raising=False)
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool, provider=provider)
    org_id = await _pool_org(pool, pool_id)
    body = {**_deploy_payload(pool_id), "engine": "vllm-omni"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))
    assert response.status_code == 422, response.text
    assert ("approved worker release" if provider == "worker" else "INFERIA_IMAGE_VLLM_OMNI") in response.text
    async with pool.acquire() as c:
        assert not await c.fetchval("SELECT COUNT(*) FROM compute_inventory WHERE pool_id=$1", pool_id)


@pytest.mark.parametrize("engine", ["vllm-omni"])
async def test_deploy_vllm_omni_on_nosana_returns_422(app_and_pool, engine):
    """Direct providers without an Omni launcher are rejected before placement."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(
        pool, provider="nosana", instance_type="nosana-gpu", region="global",
    )
    org_id = await _pool_org(pool, pool_id)

    body = {
        "model_name": f"{engine}-on-nosana",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": engine,
        "org_id": org_id,
        "configuration": {"artifact_uri": "hf://some-model"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    assert r.status_code == 422, r.text
    assert "aws" in r.text.lower()

    # Nothing provisioned: zero placeholder nodes for this pool.
    async with pool.acquire() as c:
        inv_count = await c.fetchval(
            "SELECT COUNT(*) FROM compute_inventory WHERE pool_id=$1", pool_id,
        )
    assert inv_count == 0


@pytest.mark.parametrize("engine", ["vllm-omni", "inferia-diffusion"])
async def test_deploy_site_engine_on_aws_no_ami_succeeds(app_and_pool, engine, monkeypatch):
    """On an AWS pool, vllm-omni / inferia-diffusion deploy WITHOUT an ami_id
    (they deploy like sglang/ollama — no engine AMI). ColdStart on an empty
    pool → 202 PENDING_NODE, i.e. validation passed."""
    monkeypatch.setenv("INFERIA_IMAGE_VLLM_OMNI", "mirror.example/omni@sha256:" + "a" * 64)
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)  # provider defaults to aws
    org_id = await _pool_org(pool, pool_id)

    body = {
        "model_name": f"{engine}-on-aws",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": engine,
        "org_id": org_id,
        # no ami_id — must be accepted for these engines
        "configuration": {"artifact_uri": "hf://some-model"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body, headers=_org_header(org_id))

    assert r.status_code == 202, r.text
    assert r.json()["state"] == "PENDING_NODE"


async def test_build_provisioning_spec_ami_id_override():
    """ami_id kwarg takes precedence over pool_meta.ami_id in the spec."""
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": ["us-east-1"],
    }
    # pool_meta has a stale pool-level ami_id
    meta = {"ami_id": "ami-pool-level"}
    spec = await deployment_server._build_provisioning_spec(
        pool_row=pool_row,
        pool_meta=meta,
        decision=_Decision(),
        org_id="o",
        ami_id="ami-deploy-level",
    )
    # deploy-level ami_id wins
    assert spec["ami_id"] == "ami-deploy-level"


async def test_build_provisioning_spec_ami_id_absent_when_none():
    """When ami_id is None and pool_meta has no ami_id, the key is absent
    from the spec so resolve_ami's auto-pick still applies."""
    pool_row = {
        "id": uuid4(),
        "allowed_gpu_types": ["g6.xlarge"],
        "provider_pool_id": "aws/g6.xlarge",
        "region_constraint": ["us-east-1"],
    }
    spec = await deployment_server._build_provisioning_spec(
        pool_row=pool_row,
        pool_meta={},
        decision=_Decision(),
        org_id="o",
        ami_id=None,
    )
    assert "ami_id" not in spec


# ---------------------------------------------------------------------------
# Unit tests for HF token injection in deploy_model
# ---------------------------------------------------------------------------

async def test_deploy_hf_token_name_injects_hf_token(app_and_pool):
    """hf_token_name resolves server-side and injects HF_TOKEN into
    configuration.env for the worker. The raw token never leaves the server."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    # Seed a ready node so we get a warm-path DEPLOYING and can introspect
    # the load_model call's spec.env for HF_TOKEN.
    await _seed_ready_node(pool, pool_id, gpu_total=4)

    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="",
        endpoint_url="http://127.0.0.1:9001",
    )

    # Patch resolve_hf_token so no real provider config is needed.
    from unittest.mock import patch

    from unittest.mock import AsyncMock as _AsyncMock
    with patch(
        "orchestration.models.model_deployment"
        ".hf_token_resolver.resolve_hf_token",
        new_callable=_AsyncMock,
        return_value="hf_secret_tok",
    ):
        body_payload = {
            "model_name": "hf-model-inject",
            "model_version": "v1",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-0abc",
            "hf_token_name": "prod-token",
            "configuration": {"artifact_uri": "hf://gated-model"},
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post("/deployment/deploy", json=body_payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    # Confirm load_model was called with HF_TOKEN in spec.env
    call_kwargs = app.state.worker_controller.load_model.await_args.kwargs
    spec_env = call_kwargs["spec"].get("env", {})
    assert spec_env.get("HF_TOKEN") == "hf_secret_tok", (
        f"HF_TOKEN not injected; env was: {spec_env}"
    )


async def test_deploy_hf_token_name_does_not_clobber_explicit_hf_token(app_and_pool):
    """If configuration.env already carries HF_TOKEN, hf_token_name must not
    overwrite it (setdefault semantics)."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)
    await _seed_ready_node(pool, pool_id, gpu_total=4)

    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="",
        endpoint_url="http://127.0.0.1:9002",
    )

    from unittest.mock import patch

    from unittest.mock import AsyncMock as _AsyncMock
    with patch(
        "orchestration.models.model_deployment"
        ".hf_token_resolver.resolve_hf_token",
        new_callable=_AsyncMock,
        return_value="hf_from_name",
    ):
        body_payload = {
            "model_name": "hf-model-noclobber",
            "model_version": "v1",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-0abc",
            "hf_token_name": "prod-token",
            # Explicit HF_TOKEN in env — must NOT be replaced by the resolver
            "configuration": {
                "artifact_uri": "hf://gated-model",
                "env": {"HF_TOKEN": "hf_explicit"},
            },
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post("/deployment/deploy", json=body_payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    call_kwargs = app.state.worker_controller.load_model.await_args.kwargs
    spec_env = call_kwargs["spec"].get("env", {})
    assert spec_env.get("HF_TOKEN") == "hf_explicit", (
        f"Explicit HF_TOKEN was clobbered; env: {spec_env}"
    )


async def test_deploy_hf_token_name_not_found_no_injection(app_and_pool):
    """If resolve_hf_token returns None (token not found), no HF_TOKEN is
    injected — the deploy proceeds normally without it."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)
    await _seed_ready_node(pool, pool_id, gpu_total=4)

    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="",
        endpoint_url="http://127.0.0.1:9003",
    )

    from unittest.mock import patch

    from unittest.mock import AsyncMock as _AsyncMock
    with patch(
        "orchestration.models.model_deployment"
        ".hf_token_resolver.resolve_hf_token",
        new_callable=_AsyncMock,
        return_value=None,
    ):
        body_payload = {
            "model_name": "hf-model-notfound",
            "model_version": "v1",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-0abc",
            "hf_token_name": "nonexistent-token",
            "configuration": {"artifact_uri": "hf://public-model"},
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post("/deployment/deploy", json=body_payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    call_kwargs = app.state.worker_controller.load_model.await_args.kwargs
    spec_env = call_kwargs["spec"].get("env", {})
    assert "HF_TOKEN" not in spec_env


# ---------------------------------------------------------------------------
# Tests for ami_id persistence in configuration (completeness fix)
# ---------------------------------------------------------------------------


async def test_deploy_vllm_ami_id_persisted_in_configuration(app_and_pool):
    """ami_id is stashed in configuration at deploy time so /start resume can
    reuse the operator-selected AMI instead of falling back to resolve_ami.

    Verify: after a successful /deploy with ami_id='ami-x', the DB row's
    configuration jsonb contains ``ami_id == 'ami-x'``.
    """
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)

    body_payload = {
        "model_name": "ami-persist-test",
        "model_version": "v1",
        "replicas": 1,
        "gpu_per_replica": 1,
        "pool_id": str(pool_id),
        "engine": "vllm",
        "org_id": org_id,
        "ami_id": "ami-persist123",
        "configuration": {"artifact_uri": "hf://ami-persist-model"},
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=body_payload, headers=_org_header(org_id))

    # ColdStart => 202 PENDING_NODE
    assert r.status_code == 202, r.text
    deploy_id = UUID(r.json()["deployment_id"])

    async with pool.acquire() as c:
        raw_cfg = await c.fetchval(
            "SELECT configuration FROM model_deployments WHERE deployment_id=$1",
            deploy_id,
        )

    import json as _json
    cfg = _json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
    assert isinstance(cfg, dict), f"configuration is not a dict: {cfg!r}"
    assert cfg.get("ami_id") == "ami-persist123", (
        f"ami_id not persisted in configuration; got: {cfg}"
    )


async def test_deploy_vllm_ami_id_in_configuration_alongside_hf_token(app_and_pool):
    """When both ami_id and hf_token_name are provided, both land in
    configuration: configuration['ami_id'] == req.ami_id and
    configuration['env']['HF_TOKEN'] == resolved token."""
    app, pool = app_and_pool
    pool_id = await _seed_pool(pool)
    org_id = await _pool_org(pool, pool_id)
    await _seed_ready_node(pool, pool_id, gpu_total=4)

    from orchestration.workers.worker_controller.protocol import (
        CommandResultBody,
    )
    app.state.worker_controller.load_model.return_value = CommandResultBody(
        in_reply_to="x", status="ok", detail="",
        endpoint_url="http://127.0.0.1:9010",
    )

    from unittest.mock import patch

    from unittest.mock import AsyncMock as _AsyncMock
    with patch(
        "orchestration.models.model_deployment"
        ".hf_token_resolver.resolve_hf_token",
        new_callable=_AsyncMock,
        return_value="hf_combined_tok",
    ):
        body_payload = {
            "model_name": "ami-hf-combined",
            "model_version": "v1",
            "replicas": 1,
            "gpu_per_replica": 1,
            "pool_id": str(pool_id),
            "engine": "vllm",
            "org_id": org_id,
            "ami_id": "ami-combined456",
            "hf_token_name": "prod-token",
            "configuration": {"artifact_uri": "hf://gated-combined"},
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post("/deployment/deploy", json=body_payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    deploy_id = UUID(r.json()["deployment_id"])

    import json as _json
    async with pool.acquire() as c:
        raw_cfg = await c.fetchval(
            "SELECT configuration FROM model_deployments WHERE deployment_id=$1",
            deploy_id,
        )
    cfg = _json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
    assert isinstance(cfg, dict)
    assert cfg.get("ami_id") == "ami-combined456", (
        f"ami_id not persisted; configuration={cfg}"
    )
    assert cfg.get("env", {}).get("HF_TOKEN") == "hf_combined_tok", (
        f"HF_TOKEN not persisted alongside ami_id; configuration={cfg}"
    )


# ---------------------------------------------------------------------------
# External workloads
# ---------------------------------------------------------------------------

async def test_deploy_external_workload_runs_without_pool(app_and_pool):
    """An external provider deploy carries no compute pool.

    The dashboard sends the nil UUID as ``pool_id``; looking it up returned
    404 pool not found. The workload must short-circuit to RUNNING with a NULL
    pool_id, no provisioning, and ``workload_type`` persisted into
    ``configuration`` so the resume path recognises it too.
    """
    app, pool = app_and_pool
    org_id = str(uuid4())
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO organizations(id, name) VALUES($1, $2) "
            "ON CONFLICT DO NOTHING",
            org_id, f"o-{org_id}",
        )

    payload = {
        "model_name": f"ext-{uuid4()}",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 0,
        "workload_type": "external",
        "pool_id": "00000000-0000-0000-0000-000000000000",
        "engine": "openai",
        "configuration": {"provider": "openai", "model": "gpt-4o"},
        "org_id": org_id,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    assert r.json()["state"] == "RUNNING"

    deploy_id = UUID(r.json()["deployment_id"])
    async with pool.acquire() as c:
        row = await c.fetchrow(
            "SELECT pool_id, target_pool_id, target_node_id, state, configuration "
            "FROM model_deployments WHERE deployment_id=$1",
            deploy_id,
        )
    assert row["state"] == "RUNNING"
    assert row["pool_id"] is None
    assert row["target_pool_id"] is None
    assert row["target_node_id"] is None  # no placement happened

    raw_cfg = row["configuration"]
    cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
    assert cfg["workload_type"] == "external", (
        f"workload_type not persisted; /start would treat this as inference. "
        f"configuration={cfg}"
    )
    assert cfg["provider"] == "openai"  # request config preserved

    # Returning before place_and_provision must enqueue no provisioning job.
    async with pool.acquire() as c:
        jobs = await c.fetchval(
            "SELECT COUNT(*) FROM provisioning_jobs WHERE org_id=$1", org_id,
        )
    assert jobs == 0, "external deploy enqueued a provisioning job"

    app.state.worker_controller.load_model.assert_not_called()


async def test_deploy_external_workload_ignores_missing_pool_id(app_and_pool):
    """External deploys must not require pool_id at all, not just tolerate the
    nil UUID the current dashboard happens to send."""
    app, pool = app_and_pool
    org_id = str(uuid4())
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO organizations(id, name) VALUES($1, $2) "
            "ON CONFLICT DO NOTHING",
            org_id, f"o-{org_id}",
        )

    payload = {
        "model_name": f"ext-{uuid4()}",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 0,
        "workload_type": "external",
        "engine": "anthropic",
        "configuration": {"provider": "anthropic"},
        "org_id": org_id,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=payload, headers=_org_header(org_id))

    assert r.status_code == 200, r.text
    assert r.json()["state"] == "RUNNING"


async def test_deploy_external_workload_still_rejects_duplicate_name(app_and_pool):
    """The short-circuit runs before the duplicate-name guard's old position,
    so the guard has to be applied on the external path too. Second deploy of
    the same name in the same org is a 409, not a second RUNNING row."""
    app, pool = app_and_pool
    org_id = str(uuid4())
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO organizations(id, name) VALUES($1, $2) "
            "ON CONFLICT DO NOTHING",
            org_id, f"o-{org_id}",
        )

    payload = {
        "model_name": f"ext-dup-{uuid4()}",
        "model_version": "latest",
        "replicas": 1,
        "gpu_per_replica": 0,
        "workload_type": "external",
        "engine": "openai",
        "configuration": {"provider": "openai"},
        "org_id": org_id,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = await client.post("/deployment/deploy", json=payload, headers=_org_header(org_id))
        second = await client.post("/deployment/deploy", json=payload, headers=_org_header(org_id))

    assert first.status_code == 200, first.text
    assert second.status_code == 409, second.text

    async with pool.acquire() as c:
        count = await c.fetchval(
            "SELECT COUNT(*) FROM model_deployments "
            "WHERE model_name=$1 AND org_id=$2",
            payload["model_name"], org_id,
        )
    assert count == 1


async def test_deploy_compute_workload_still_requires_pool_id(app_and_pool):
    """The external branch must not weaken the compute path: an inference
    deploy with no pool_id is still a 422."""
    app, _pool = app_and_pool
    payload = {
        "model_name": "no-pool",
        "model_version": "v1",
        "replicas": 1,
        "gpu_per_replica": 1,
        "engine": "vllm",
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.post("/deployment/deploy", json=payload, headers=_org_header(str(uuid4())))

    assert r.status_code == 422, r.text
