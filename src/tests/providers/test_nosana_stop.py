"""Exercise paid-job teardown with the real adapter and a local HTTP service."""

from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from inferia_nosana import nosana_adapter
from orchestration.provisioning.engine.registry import _deprovision_direct_node


pytestmark = pytest.mark.asyncio
STOP = "/nosana/jobs/stop"
NODE = {"provider": "nosana", "provider_instance_id": "job-1"}


@pytest.fixture(autouse=True)
def local_service(httpserver, monkeypatch):
    monkeypatch.setattr(nosana_adapter, "NOSANA_SIDECAR_URL", httpserver.url_for(""))
    monkeypatch.setattr(nosana_adapter, "internal_headers", {"X-Internal-API-Key": "test-only"})


async def test_stop_uses_the_requested_account_and_accepts_confirmation(httpserver):
    httpserver.expect_oneshot_request(
        STOP,
        method="POST",
        headers={"X-Internal-API-Key": "test-only"},
        json={"jobAddress": "job-1", "credentialName": "pool-account"},
    ).respond_with_json({"status": "stopped", "deploymentId": "deployment-1"})
    assert await _deprovision_direct_node(NODE, pool_credential_name="pool-account") == (True, None)


@pytest.mark.parametrize("status", [301, 307, 401, 404, 500, 503])
async def test_unconfirmed_stop_reaches_the_failure_marker(httpserver, caplog, status):
    httpserver.expect_oneshot_request(STOP, method="POST").respond_with_json(
        {"error": "private-provider-detail"}, status=status, headers={"Location": "/retry"}
    )
    ok, error = await _deprovision_direct_node(NODE)
    assert not ok and f"HTTP {status}" in error
    assert "private-provider-detail" not in error + caplog.text
    assert len(httpserver.log) == 1


async def test_pending_stop_keeps_the_registry_failure_marker(httpserver):
    httpserver.expect_oneshot_request(STOP).respond_with_json({"status": "stopping"})
    ok, error = await _deprovision_direct_node(NODE)
    assert not ok and "did not confirm" in error


async def test_pending_stop_polls_the_deployment_without_a_second_write(httpserver):
    httpserver.expect_ordered_request(STOP, method="POST").respond_with_json(
        {"status": "stopping", "deploymentId": "deployment-1"}
    )
    for state in ("STOPPING", "STOPPED"):
        httpserver.expect_ordered_request(
            "/nosana/jobs/deployment-1",
            method="GET",
            query_string={"credentialName": "pool-account"},
        ).respond_with_json({"jobState": state})
    with patch.object(nosana_adapter.asyncio, "sleep", new_callable=AsyncMock):
        assert await _deprovision_direct_node(NODE, pool_credential_name="pool-account") == (True, None)
    assert len(httpserver.log) == 3


@pytest.mark.parametrize("state", ["STOPPING", "RUNNING", "unknown", "FAILED"])
async def test_unconfirmed_deployment_is_left_for_reconciliation(httpserver, state):
    httpserver.expect_oneshot_request(STOP).respond_with_json(
        {"status": "stopping", "deploymentId": "deployment-1"}
    )
    with (
        patch.object(nosana_adapter.asyncio, "sleep", new_callable=AsyncMock),
        patch.object(nosana_adapter.NosanaAdapter, "get_node_status", return_value=state) as poll,
    ):
        ok, error = await _deprovision_direct_node(NODE)
    assert not ok and "did not confirm" in error
    assert poll.await_count == (4 if state == "STOPPING" else 1)
    assert len(httpserver.log) == 1


@pytest.mark.parametrize(
    "body", ['{"status":"stopping"}', '{"status":"running"}', '{}', 'null', '[]', 'invalid json']
)
async def test_success_response_requires_an_explicit_stop(httpserver, body):
    httpserver.expect_oneshot_request(STOP).respond_with_data(body, content_type="application/json")
    with pytest.raises(RuntimeError, match="Nosana"):
        await nosana_adapter.NosanaAdapter().deprovision_node(provider_instance_id="job-1")


@pytest.mark.parametrize("error_type", [aiohttp.ClientConnectionError, TimeoutError])
async def test_stop_transport_errors_do_not_expose_request_details(error_type, caplog):
    with patch.object(aiohttp.ClientSession, "post", side_effect=error_type("private-job-detail")):
        ok, error = await _deprovision_direct_node(NODE)
    assert not ok and "did not confirm" in error
    assert "private-job-detail" not in error + caplog.text
