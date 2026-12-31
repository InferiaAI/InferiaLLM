"""Encrypted pending and orphaned deployments must preserve the model pin."""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from orchestration.models.model_deployment import deployment_linker, preflight
from orchestration.models.model_deployment.service import ModelDeploymentService
from orchestration.repositories import model_deployment_repo as repository
from orchestration.v1 import model_deployment_pb2


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["list_pending_for_pool", "list_deploying_for_node"])
async def test_dispatch_restores_the_pin_and_isolates_unreadable_settings(monkeypatch, query):
    sha = "ac3b" * 10
    monkeypatch.setattr(repository, "_fernet", Fernet(Fernet.generate_key()))
    encrypted = repository._encrypt_configuration({"revision": sha, "max_model_len": 1024})
    tx = AsyncMock()
    bad, good, node_id = uuid4(), uuid4(), uuid4()
    base = {"engine": "vllm", "gpu_per_replica": 1, "inference_model": "org/model"}
    tx.fetch.return_value = [
        {**base, "id": bad, "configuration": json.dumps({"data": "unreadable"})},
        {**base, "id": good, "configuration": encrypted},
    ]
    deployments = repository.ModelDeploymentRepository(None, None)
    rows = await getattr(deployments, query)(uuid4(), tx=tx)
    assert "unreadable" not in str(rows[0])
    lookup = AsyncMock(return_value=2048)
    monkeypatch.setattr(preflight, "fetch_native_max_len", lookup)
    monkeypatch.setattr(deployment_linker, "resolve_and_apply_mirror", AsyncMock())
    controller = AsyncMock()
    linker = deployment_linker.DeploymentLinker(
        db_pool=MagicMock(), inventory_repo=MagicMock(), deployment_repo=AsyncMock(),
        worker_controller=controller,
    )
    monkeypatch.setattr(linker, "_mark_failed", AsyncMock())
    # Simulate termination during a successful load, avoiding a database connection.
    linker._deploys.update_state.return_value = False
    for row in rows:
        await linker._drive_deploy(node_id, row)
    linker._mark_failed.assert_awaited_once()
    assert linker._mark_failed.await_args.args[:3] == (node_id, bad, 1)
    lookup.assert_awaited_once_with("org/model", None, revision=sha)
    controller.load_model.assert_awaited_once()
    spec = controller.load_model.await_args.kwargs["spec"]
    assert spec["deployment_id"] == str(good)
    assert spec["config"] == {"revision": sha, "max_model_len": 1024, "native_max_model_len": 2048}


@pytest.mark.parametrize("missing_key", [False, True])
def test_lost_key_never_degrades_to_an_empty_configuration(monkeypatch, missing_key):
    monkeypatch.setattr(repository, "_fernet", Fernet(Fernet.generate_key()))
    stored = repository._encrypt_configuration({"revision": "a" * 40})
    other_key = None if missing_key else Fernet(Fernet.generate_key())
    monkeypatch.setattr(repository, "_fernet", other_key)
    with pytest.raises(repository.DeploymentConfigurationError):
        repository._decrypted({"configuration": stored})
    legacy = {"configuration": '{"dtype":"auto"}'}
    assert repository._decrypted(legacy) == legacy


@pytest.mark.asyncio
async def test_background_scans_skip_only_unreadable_rows_and_listing_preserves_state(monkeypatch, caplog):
    monkeypatch.setattr(repository, "_fernet", Fernet(Fernet.generate_key()))
    pool = MagicMock()
    conn = AsyncMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    deployments = repository.ModelDeploymentRepository(pool, None)
    base = {"state": "RUNNING", "gpu_per_replica": 1, "replicas": 1}
    pin = {"revision": "a" * 40}
    bad, good = uuid4(), uuid4()
    conn.fetch.return_value = [
        {**base, "deployment_id": bad, "configuration": '{"data":"never-show-this"}'},
        {**base, "deployment_id": good, "configuration": repository._encrypt_configuration(pin)},
    ]
    for rows in (
        await deployments.list_auto_replica_deployments(),
        await deployments.list_by_state("RUNNING"),
    ):
        assert [row["deployment_id"] for row in rows] == [good]
        assert json.loads(rows[0]["configuration"]) == pin
    assert str(bad) in caplog.text and "never-show-this" not in caplog.text

    controller = MagicMock(list_deployments=deployments.list)
    response = await ModelDeploymentService(controller).ListDeployments(
        model_deployment_pb2.ListDeploymentsRequest(), AsyncMock(),
    )
    assert [d.deployment_id for d in response.deployments] == [str(bad), str(good)]
    unreadable, healthy = response.deployments
    assert unreadable.state == healthy.state == "RUNNING"
    assert unreadable.configuration == "{}"
    assert unreadable.error_message == "Cannot decrypt deployment configuration"
    assert "never-show-this" not in str(response)
    assert not healthy.error_message
    assert json.loads(healthy.configuration) == pin
    conn.execute.assert_not_called()
