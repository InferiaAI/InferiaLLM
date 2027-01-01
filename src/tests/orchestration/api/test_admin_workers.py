"""Tests for the /v1/admin/workers/* admin router."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from fastapi import FastAPI

import httpx as _httpx
from fastapi.testclient import TestClient
from httpx import ASGITransport  # noqa: E402

from orchestration.api import admin_workers
from orchestration.workers.worker_controller.auth import (
    WorkerAuth,
)
from orchestration.workers.worker_controller.registry import (
    WorkerConn,
    WorkerRegistry,
)


SECRET = "test-secret-key-at-least-32-chars-long!"
POOL_ID = "00000000-0000-0000-0000-000000000001"
# Every pool and worker here belongs to ORG; ownership is tested in
# test_node_ownership.py.
ORG = "org-1"
NODE_ID = "11111111-2222-3333-4444-555555555555"


class FakeInventory:
    def __init__(self):
        self.terminated: list[str] = []
        self.workers: list[dict] = []
        self.allow_pool: bool = True

    async def list_workers(self, *, pool_id):
        if not self.allow_pool:
            return []
        return list(self.workers)

    async def mark_terminated_worker(self, *, node_id):
        self.terminated.append(node_id)

    async def get_node_by_id(self, node_id):
        for w in self.workers:
            if w["id"] == node_id:
                return {**w, "pool_id": w.get("pool_id") or POOL_ID}
        return None


class FakePoolRepo:
    def __init__(self, pool=None, token="test-pool-inference-token"):
        self.pool = pool
        self.token = token

    async def get(self, pool_id):
        return self.pool

    async def get_or_generate_inference_token(self, *, pool_id):
        return self.token


class FakeWS:
    def __init__(self):
        self.sent: list = []
        self.closed = False

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed = True


def fake_require_permission(perm: str):
    """RBAC checker stub for tests.

    Tests set Authorization to a comma-separated list of granted
    permissions (e.g. ``Bearer deployment:read,deployment:create``).
    Returns a callable that admin_workers._need_perm invokes with the
    Authorization header value as a single positional argument.
    """
    from fastapi import HTTPException

    def check(authorization: str | None):
        granted = (authorization or "").replace("Bearer ", "").split(",")
        granted = [p.strip() for p in granted]
        if perm not in granted:
            raise HTTPException(status_code=403, detail=f"missing {perm}")
        return True
    return check


@pytest.fixture
def app_and_deps():
    app = FastAPI()
    auth = WorkerAuth(secret_key=SECRET, algorithm="HS256")
    registry = WorkerRegistry()
    inventory = FakeInventory()
    pool_repo = FakePoolRepo(pool={
        "id": POOL_ID, "pool_name": "p", "lifecycle_state": "running", "owner_type": "organization", "owner_id": ORG,
    })

    admin_workers.configure(
        worker_auth=auth,
        worker_registry=registry,
        inventory_repo=inventory,
        pool_repo=pool_repo,
        control_plane_external_url="https://control.example.com",
        require_permission=fake_require_permission,
    )
    app.include_router(admin_workers.router)
    return app, auth, registry, inventory, pool_repo


@pytest.fixture(autouse=True)
def minted(monkeypatch):
    """Single-use tokens the route stored, as (pool_id, org_id, ttl_seconds)."""
    calls = {}

    async def _mint(*, pool_id, org_id, ttl_seconds):
        token = f"single-use-{len(calls)}"
        calls[token] = (pool_id, org_id, ttl_seconds)
        return token

    monkeypatch.setattr(admin_workers, "_mint_single_use_token", _mint)
    return calls


# ---------------------------------------------------------------------------
# POST /v1/admin/workers/tokens
# ---------------------------------------------------------------------------


class TestMintToken:
    @pytest.mark.parametrize("same_host", [True, False])
    def test_network_mode(self, app_and_deps, monkeypatch, same_host):
        monkeypatch.setenv("APP_PORT", "18000")
        app, *_ = app_and_deps
        result = TestClient(app).post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID, "same_host": same_host},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert result.status_code == 200
        data = result.json()
        assert data["same_host"] is same_host
        compose = yaml.safe_load(data["compose_snippet"])
        worker = compose["services"]["worker"]
        env = data["env_snippet"]
        if same_host:
            assert "ports" not in worker and "INFERENCE_PORT=" not in env
            assert worker["networks"] == ["platform"]
            assert compose["networks"]["platform"] == {
                "external": True, "name": "${WORKER_NETWORK:-deploy_inferia-net}",
            }
            assert "WORKER_NETWORK=deploy_inferia-net\n" in env
            assert "CONTROL_PLANE_URL=http://inferia-app:18000/api\n" in env
            assert "WORKER_ADVERTISE_URL=http://inferia-worker:8080\n" in env
        else:
            assert "networks" not in compose and "WORKER_NETWORK=" not in env
            assert worker["ports"] == ["${INFERENCE_PORT}:8080"]
            assert "INFERENCE_PORT=8080\n" in env
            assert "CONTROL_PLANE_URL=https://control.example.com/api\n" in env

    @pytest.mark.parametrize("repo, policy", [
        ("inferia-worker", "never"),
        ("registry.example.com/team/worker", "missing"),
    ])
    def test_happy_path(self, app_and_deps, minted, monkeypatch, repo, policy):
        monkeypatch.setattr(admin_workers.settings, "worker_image", repo)
        monkeypatch.setattr(admin_workers.settings, "worker_image_tag", "local")
        app, auth, *_ = app_and_deps
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID, "ttl_hours": 1},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["pool_id"] == POOL_ID
        assert data["control_plane_url"] == "https://control.example.com"
        assert data["inference_token"] == "test-pool-inference-token"
        assert data["expires_at"] > int(time.time())
        # Verify the env_snippet is multi-line with required keys.
        snippet = data["env_snippet"]
        assert data["worker_image"] == f"{repo}:local"
        assert f"INFERIA_WORKER_IMAGE={repo}:local\n" in snippet
        assert f"pull_policy: {policy}\n" in data["compose_snippet"]
        for key in (
            "CONTROL_PLANE_URL=", "BOOTSTRAP_TOKEN=", "POOL_ID=",
            "INFERENCE_TOKEN=", "NODE_NAME=", "WORKER_ADVERTISE_URL=",
        ):
            assert key in snippet
        # A stored single-use token for this pool and its org, not a reusable JWT.
        assert minted[data["bootstrap_token"]] == (POOL_ID, ORG, 3600)
        assert f"BOOTSTRAP_TOKEN={data['bootstrap_token']}" in snippet

    def test_default_ttl_is_one_hour(self, app_and_deps, minted):
        app, auth, *_ = app_and_deps
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 200
        # exp ≈ now + 3600 (±60s tolerance for test runtime).
        delta = r.json()["expires_at"] - int(time.time())
        assert 3500 < delta < 3700
        assert minted[r.json()["bootstrap_token"]][2] == 3600

    def test_ttl_capped_at_24_hours(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID, "ttl_hours": 100},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 422

    def test_ttl_below_one_rejected(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID, "ttl_hours": 0},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 422

    def test_missing_permission_rejected(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer some_other_perm"},
        )
        assert r.status_code == 403

    def test_pool_not_found(self, app_and_deps):
        app, _auth, _reg, _inv, pool_repo = app_and_deps
        pool_repo.pool = None
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 404

    def test_pool_terminated_conflict(self, app_and_deps):
        app, _auth, _reg, _inv, pool_repo = app_and_deps
        pool_repo.pool["lifecycle_state"] = "terminated"
        client = TestClient(app)
        r = client.post(
            "/v1/admin/workers/tokens",
            json={"pool_id": POOL_ID},
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:create"},
        )
        assert r.status_code == 409


# ---------------------------------------------------------------------------
# GET /v1/admin/workers/pool/{pool_id}
# ---------------------------------------------------------------------------


class TestListWorkers:
    def test_last_report_is_scoped_to_the_node_and_excludes_unrelated_metadata(self, app_and_deps):
        app, _, _, inventory, _ = app_and_deps
        card = {"index": 0, "name": "H100", "mem_total_mib": 81560}
        inventory.workers = [{
            "id": NODE_ID, "gpu_total": 1, "ram_gb_total": 256, "state": "ready",
            "metadata": {"gpu_inventory": [{**card, "private": "omit-me"}]},
        }]
        response = TestClient(app).get(
            f"/v1/admin/workers/pool/{POOL_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:read"},
        )
        worker, = response.json()["workers"]
        assert worker["connected"] is False
        assert worker["last_reported_gpus"] == [card]
        assert worker["allocatable"]["memory_gb"] == "256"
        assert "omit-me" not in response.text

    def test_returns_workers_with_connection_state(self, app_and_deps):
        app, _auth, registry, inventory, _pool = app_and_deps
        inventory.workers = [
            {
                "id": "node-a", "pool_id": POOL_ID, "node_name": "n1",
                "agent_kind": "worker", "state": "ready",
                "advertise_url": "http://a", "last_heartbeat": None,
                "metadata": {"used": {"cpu_pct": "5"}, "loaded_models": ["d1"]},
                "gpu_total": 1, "vcpu_total": 8, "ram_gb_total": 32,
            },
            {
                "id": "node-b", "pool_id": POOL_ID, "node_name": "n2",
                "agent_kind": "worker", "state": "provisioning",
                "advertise_url": "http://b", "last_heartbeat": None,
                "metadata": None,
                "gpu_total": 2, "vcpu_total": 16, "ram_gb_total": 64,
            },
        ]
        # node-a is connected; node-b is not.
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(registry.attach(
                "node-a", WorkerConn(ws=FakeWS(), pool_id=POOL_ID),
            ))
        finally:
            loop.close()

        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/pool/{POOL_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:read"},
        )
        assert r.status_code == 200, r.text
        workers = r.json()["workers"]
        assert len(workers) == 2
        by_id = {w["node_id"]: w for w in workers}
        assert by_id["node-a"]["connected"] is True
        assert by_id["node-b"]["connected"] is False
        assert by_id["node-a"]["loaded_models"] == ["d1"]
        assert by_id["node-a"]["used"]["cpu_pct"] == "5"

    def test_empty_pool(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/pool/{POOL_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:read"},
        )
        assert r.status_code == 200
        assert r.json() == {"workers": []}

    def test_missing_permission(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/pool/{POOL_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer some_other_perm"},
        )
        assert r.status_code == 403


# ---------------------------------------------------------------------------
# DELETE /v1/admin/workers/{node_id}
# ---------------------------------------------------------------------------


class TestRevokeWorker:
    def test_marks_terminated_and_closes_ws(self, app_and_deps):
        app, _auth, registry, inventory, _pool = app_and_deps
        inventory.workers = [{"id": NODE_ID, "agent_kind": "worker"}]
        ws = FakeWS()
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(registry.attach(
                NODE_ID, WorkerConn(ws=ws, pool_id=POOL_ID),
            ))
        finally:
            loop.close()

        client = TestClient(app)
        r = client.delete(
            f"/v1/admin/workers/{NODE_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
        )
        assert r.status_code == 204
        assert NODE_ID in inventory.terminated
        assert ws.closed is True

    def test_idempotent_on_already_terminated(self, app_and_deps):
        app, *_, inventory, _pool = app_and_deps
        inventory.workers = [{"id": NODE_ID, "agent_kind": "worker"}]
        client = TestClient(app)
        r1 = client.delete(
            f"/v1/admin/workers/{NODE_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
        )
        r2 = client.delete(
            f"/v1/admin/workers/{NODE_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
        )
        assert r1.status_code == 204
        # Second call still succeeds because mark_terminated_worker is
        # idempotent at the SQL level.
        assert r2.status_code in (204, 404)  # 404 acceptable if the row check fires

    def test_unknown_node_returns_404(self, app_and_deps):
        app, *_, inventory, _pool = app_and_deps
        inventory.workers = []
        client = TestClient(app)
        r = client.delete(
            f"/v1/admin/workers/{NODE_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
        )
        assert r.status_code == 404

    def test_missing_permission(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.delete(
            f"/v1/admin/workers/{NODE_ID}",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer some_other_perm"},
        )
        assert r.status_code == 403


# ---------------------------------------------------------------------------
# DELETE /v1/admin/workers/{node_id} — AWS branch (destroys EC2).
# ---------------------------------------------------------------------------


from orchestration.provisioning.engine import aws_deprovision  # noqa: E402
from orchestration.state_machine.jobs import (  # noqa: E402
    repository as jobs_repository,
)


class AwsFakeInventory(FakeInventory):
    """FakeInventory extended with mark_terminating_node + provider awareness."""

    def __init__(self):
        super().__init__()
        self.terminating_calls: list[str] = []

    async def mark_terminating_node(self, *, node_id):
        self.terminating_calls.append(node_id)


class FakeDbPool:
    def acquire(self):
        class _Ctx:
            async def __aenter__(_self):
                class _Conn:
                    async def execute(_c, *a, **kw):
                        pass
                return _Conn()
            async def __aexit__(_self, *a):
                return None
        return _Ctx()


@pytest.fixture
def aws_app_and_deps():
    from orchestration.api import admin_workers as _aw
    from orchestration.workers.worker_controller.auth import (
        WorkerAuth,
    )
    from orchestration.workers.worker_controller.registry import (
        WorkerRegistry,
    )

    app = FastAPI()
    auth = WorkerAuth(secret_key=SECRET, algorithm="HS256")
    registry = WorkerRegistry()
    inventory = AwsFakeInventory()
    pool_repo = FakePoolRepo(pool={
        "id": POOL_ID, "pool_name": "p", "lifecycle_state": "running", "owner_type": "organization", "owner_id": ORG,
    })
    _aw.configure(
        worker_auth=auth,
        worker_registry=registry,
        inventory_repo=inventory,
        pool_repo=pool_repo,
        control_plane_external_url="https://control.example.com",
        require_permission=fake_require_permission,
        db_pool=FakeDbPool(),
    )
    app.include_router(_aw.router)
    return app, inventory


# ---------------------------------------------------------------------------
# DELETE /v1/admin/workers/{node_id} — DePIN (nosana) branch.
#
# A DePIN node records a `provider_instance_id` (the Nosana job address) that
# keeps the EXTERNAL PAID job running until the adapter stops it. The legacy
# delete branch only marked the inventory row terminated — leaking the job.
# Now, for direct-provision providers, the handler must call
# adapter.deprovision_node BEFORE marking terminated.
# ---------------------------------------------------------------------------


from orchestration.provisioning.engine import registry as engine_registry  # noqa: E402
from inferia_nosana.nosana_adapter import NosanaAdapter  # noqa: E402


class DepinFakeInventory(FakeInventory):
    """FakeInventory with a deprovision_failed marker recorder."""

    def __init__(self):
        super().__init__()
        self.deprovision_failed_marks: list[str] = []
        self.deprovision_failed_reasons: dict[str, str | None] = {}

    async def mark_deprovision_failed_worker(self, *, node_id, reason=None):
        self.deprovision_failed_marks.append(node_id)
        self.deprovision_failed_reasons[node_id] = reason


@pytest.fixture
def depin_app_and_deps():
    from orchestration.api import admin_workers as _aw

    app = FastAPI()
    auth = WorkerAuth(secret_key=SECRET, algorithm="HS256")
    registry = WorkerRegistry()
    inventory = DepinFakeInventory()
    pool_repo = FakePoolRepo(pool={
        "id": POOL_ID, "pool_name": "p", "lifecycle_state": "running", "owner_type": "organization", "owner_id": ORG,
        "provider_credential_name": "nosana-cred-1",
    })
    _aw.configure(
        worker_auth=auth,
        worker_registry=registry,
        inventory_repo=inventory,
        pool_repo=pool_repo,
        control_plane_external_url="https://control.example.com",
        require_permission=fake_require_permission,
        db_pool=FakeDbPool(),
    )
    app.include_router(_aw.router)
    return app, inventory, pool_repo


class TestRevokeDepinWorker:
    @pytest.mark.asyncio
    async def test_nosana_worker_deprovisions_then_terminates_204(
        self, depin_app_and_deps,
    ):
        app, inventory, _pool = depin_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "nosana", "provider": "nosana",
            "pool_id": POOL_ID, "provider_instance_id": "job-addr-123",
        }]
        fake_adapter = AsyncMock(spec=NosanaAdapter)

        with patch.object(
            engine_registry, "get_adapter", return_value=fake_adapter,
        ):
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )

        assert r.status_code == 204, r.text
        # deprovision_node awaited ONCE with the node's instance id + the
        # pool's credential name.
        fake_adapter.deprovision_node.assert_awaited_once_with(
            provider_instance_id="job-addr-123",
            provider_credential_name="nosana-cred-1",
        )
        # Then the node is marked terminated.
        assert NODE_ID in inventory.terminated

    @pytest.mark.asyncio
    async def test_nosana_placeholder_pii_skips_deprovision(
        self, depin_app_and_deps,
    ):
        app, inventory, _pool = depin_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "nosana", "provider": "nosana",
            "pool_id": POOL_ID, "provider_instance_id": "placeholder:abc",
        }]
        fake_adapter = AsyncMock(spec=NosanaAdapter)
        with patch.object(
            engine_registry, "get_adapter", return_value=fake_adapter,
        ):
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )
        assert r.status_code == 204, r.text
        fake_adapter.deprovision_node.assert_not_called()
        assert NODE_ID in inventory.terminated

    @pytest.mark.asyncio
    async def test_nosana_deprovision_failure_still_terminates(
        self, depin_app_and_deps,
    ):
        """A deprovision failure must NOT wedge the row: the node is still
        marked terminated AND the failure is surfaced (marker), not swallowed."""
        app, inventory, _pool = depin_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "nosana", "provider": "nosana",
            "pool_id": POOL_ID, "provider_instance_id": "job-addr-123",
        }]
        fake_adapter = AsyncMock(spec=NosanaAdapter)
        fake_adapter.deprovision_node.side_effect = RuntimeError("sidecar down")
        with patch.object(
            engine_registry, "get_adapter", return_value=fake_adapter,
        ):
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )
        assert r.status_code == 204, r.text
        fake_adapter.deprovision_node.assert_awaited_once()
        assert NODE_ID in inventory.terminated
        # Failure surfaced, not silently swallowed — and the error string from
        # the adapter is recorded (-> metadata.deprovision_error), not dropped.
        assert NODE_ID in inventory.deprovision_failed_marks
        assert inventory.deprovision_failed_reasons[NODE_ID] == "sidecar down"


class _FakeJobsRepoFactory:
    """Builds a fake ProvisioningJobRepository class whose force_cancel
    records its calls and returns a configurable result."""

    def __init__(self, *, result: bool = True):
        self.result = result
        self.calls: list[dict] = []

    def __call__(self, db):
        # Mimic ``ProvisioningJobRepository(db_pool)`` construction.
        outer = self

        class _Repo:
            def __init__(self, _db):
                self.db = _db

            async def force_cancel(self, *, node_id):
                outer.calls.append({"node_id": node_id})
                return outer.result

        return _Repo(db)


class TestRevokeAwsWorker:
    @pytest.mark.asyncio
    async def test_aws_worker_force_cancels_and_returns_202(self, aws_app_and_deps):
        """AWS revoke routes through the reconciler force_cancel (node-scoped
        stack), NOT the leaky pool-scoped aws_deprovision._spawn_destroy."""
        app, inventory = aws_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "worker",
            "provider": "aws", "pool_id": POOL_ID, "state": "ready",
        }]
        fake_factory = _FakeJobsRepoFactory(result=True)

        with patch.object(
            jobs_repository, "ProvisioningJobRepository", fake_factory,
        ), patch.object(aws_deprovision, "_spawn_destroy") as spawn:
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )

        assert r.status_code == 202, r.text
        body = r.json()
        assert body["node_id"] == NODE_ID
        assert body["state"] == "terminating"
        assert NODE_ID in inventory.terminating_calls
        # force_cancel was called with this node's id (UUID-coerced).
        assert len(fake_factory.calls) == 1
        assert str(fake_factory.calls[0]["node_id"]) == NODE_ID
        # The leaky pool-scoped destroy was NOT used.
        spawn.assert_not_called()

    @pytest.mark.asyncio
    async def test_aws_worker_no_live_job_falls_back_to_soft_delete(
        self, aws_app_and_deps,
    ):
        """If force_cancel finds no live job (already terminated / never
        reconciler-created), the AWS branch falls through to the idempotent
        legacy soft-delete (204)."""
        app, inventory = aws_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "worker",
            "provider": "aws", "pool_id": POOL_ID, "state": "ready",
        }]
        fake_factory = _FakeJobsRepoFactory(result=False)

        with patch.object(
            jobs_repository, "ProvisioningJobRepository", fake_factory,
        ), patch.object(aws_deprovision, "_spawn_destroy") as spawn:
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )

        assert r.status_code == 204, r.text
        assert len(fake_factory.calls) == 1
        spawn.assert_not_called()
        # Fell through to the legacy soft-delete path.
        assert NODE_ID in inventory.terminated

    @pytest.mark.asyncio
    async def test_non_aws_worker_keeps_legacy_path(self, aws_app_and_deps):
        app, inventory = aws_app_and_deps
        inventory.workers = [{
            "id": NODE_ID, "agent_kind": "worker",
            "provider": "on_prem", "pool_id": POOL_ID,
        }]
        with patch.object(aws_deprovision, "_spawn_destroy") as spawn, patch.object(
            jobs_repository, "ProvisioningJobRepository",
        ) as jobs_repo_cls:
            transport = ASGITransport(app=app)
            async with _httpx.AsyncClient(
                transport=transport, base_url="http://t",
            ) as c:
                r = await c.delete(
                    f"/v1/admin/workers/{NODE_ID}",
                    headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:delete"},
                )
        assert r.status_code == 204
        spawn.assert_not_called()
        jobs_repo_cls.assert_not_called()
        assert NODE_ID in inventory.terminated


# ---------------------------------------------------------------------------
# GET /v1/admin/workers/{node_id}/metrics
# ---------------------------------------------------------------------------


class TestNodeMetrics:
    def test_returns_latest_and_samples(self, app_and_deps):
        app, _auth, registry, inventory, _pool = app_and_deps
        inventory.workers.append({"id": NODE_ID})
        registry.record_metrics(NODE_ID, {"ts": "a", "cpu_pct": 1.0})
        registry.record_metrics(NODE_ID, {"ts": "b", "cpu_pct": 2.0})
        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/{NODE_ID}/metrics",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:read"},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert [s["ts"] for s in data["samples"]] == ["a", "b"]
        assert data["latest"]["ts"] == "b"

    def test_empty_buffer_returns_null_latest_not_404(self, app_and_deps):
        # A known node that has not reported yet: empty, not 404.
        app, _auth, _reg, inventory, _pool = app_and_deps
        inventory.workers.append({"id": NODE_ID})
        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/{NODE_ID}/metrics",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer deployment:read"},
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"latest": None, "samples": []}

    def test_requires_permission(self, app_and_deps):
        app, *_ = app_and_deps
        client = TestClient(app)
        r = client.get(
            f"/v1/admin/workers/{NODE_ID}/metrics",
            headers={"X-Organization-ID": ORG, "Authorization": "Bearer some:other"},
        )
        assert r.status_code == 403


def test_generated_worker_public_url_wins_over_legacy_environment(monkeypatch):
    from orchestration.config import Settings

    monkeypatch.setenv("CONTROL_PLANE_EXTERNAL_URL", "https://old.example.com/api")
    monkeypatch.delenv("INFERIA_CONTROL_PLANE_EXTERNAL_URL", raising=False)
    assert Settings(_env_file=None).control_plane_external_url == "https://old.example.com/api"
    monkeypatch.setenv("INFERIA_CONTROL_PLANE_EXTERNAL_URL", "https://new.example.com/api")
    assert Settings(_env_file=None).control_plane_external_url == "https://new.example.com/api"
