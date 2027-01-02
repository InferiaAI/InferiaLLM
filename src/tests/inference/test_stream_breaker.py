import uuid
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from common.admission import NotDispatched
from common.circuit_breaker import CircuitState, circuit_breaker_registry
from inference.core.service import GatewayService

URL = "https://api.example.com"


@asynccontextmanager
async def _no_limit(key):
    yield


def _upstream(statuses):
    """Serve the given status codes in order; the last one repeats."""
    statuses = list(statuses)

    async def body():
        yield b'data: {"ok": true}\n\n'

    def handler(request):
        code = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        # A generator body stays unread, like a real network response.
        return httpx.Response(code, content=body())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def service():
    adapter = MagicMock()
    adapter.get_chat_path.return_value = "/v1/chat/completions"
    adapter.transform_request.side_effect = lambda x: x
    adapter.transform_response.side_effect = lambda x: x
    with patch("inference.core.service.get_adapter", return_value=adapter), \
         patch("inference.core.service.http_client") as hc, \
         patch("inference.core.service.upstream_concurrency_limiter") as lim, \
         patch("inference.core.service.settings") as s:
        lim.limit = _no_limit
        s.upstream_allowed_internal_hosts = ""
        s.upstream_max_response_bytes = 52_428_800
        yield hc


async def _stream(key):
    return b"".join([c async for c in GatewayService.stream_upstream(URL, {"model": "m"}, {}, concurrency_key=key)])


def _breaker(key):
    return circuit_breaker_registry.get_or_create(f"upstream:{key}")


@pytest.mark.asyncio
async def test_stream_client_errors_do_not_open_breaker(service):
    key = f"k-{uuid.uuid4()}"
    service.get_client.return_value = _upstream([400])
    for _ in range(6):
        body = await _stream(key)
        assert b"circuit breaker" not in body.lower()
        assert b"error" in body.lower()
    assert _breaker(key).state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_stream_success_resets_failure_count(service):
    key = f"k-{uuid.uuid4()}"
    service.get_client.return_value = _upstream([500, 500, 500, 500, 200, 500, 500, 500, 500])
    for _ in range(9):
        await _stream(key)
    assert _breaker(key).state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_stream_success_closes_half_open_breaker(service):
    key = f"k-{uuid.uuid4()}"
    service.get_client.return_value = _upstream([500, 500, 500, 500, 500, 200])
    for _ in range(5):
        await _stream(key)
    breaker = _breaker(key)
    assert breaker.state == CircuitState.OPEN
    breaker._last_failure_time -= breaker.recovery_timeout
    assert b'"ok"' in await _stream(key)
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_call_client_errors_do_not_open_breaker(service):
    key = f"k-{uuid.uuid4()}"
    service.get_client.return_value = _upstream([400])
    for _ in range(6):
        with pytest.raises(HTTPException) as exc:
            await GatewayService.call_upstream(URL, {"model": "m"}, {}, concurrency_key=key)
        assert exc.value.status_code == 400
    assert _breaker(key).state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_stream_error_body_that_fails_to_read_still_yields_error(service):
    key = f"k-{uuid.uuid4()}"

    async def broken_body():
        yield b'{"error": "partial'
        raise httpx.ReadError("connection dropped")

    def handler(request):
        return httpx.Response(500, content=broken_body())

    service.get_client.return_value = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    body = await _stream(key)

    assert b"Upstream provider returned an error" in body


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_queued_request_observes_newly_open_circuit(service, stream):
    key = "queue"
    breaker = circuit_breaker_registry.get_or_create(f"upstream:{key}", 1)

    @asynccontextmanager
    async def wait_for_slot(deployment):
        # A concurrent request failed while this one was waiting for capacity.
        await breaker._record_failure()
        yield

    with patch("inference.core.service.upstream_concurrency_limiter.limit", wait_for_slot):
        if stream:
            assert b"circuit breaker" in await _stream(key)
        else:
            with pytest.raises(NotDispatched) as exc:
                await GatewayService.call_upstream(URL, {"model": "m"}, {}, concurrency_key=key)
            assert exc.value.reason == "circuit-open"
    service.get_client.return_value.send.assert_not_called()
    service.get_client.return_value.post.assert_not_called()


@pytest.mark.asyncio
async def test_only_one_live_recovery_stream_and_disconnect_allows_next_probe(service):
    key = "recovering"
    service.get_client.return_value = _upstream([200])
    breaker = circuit_breaker_registry.get_or_create(f"upstream:{key}", 1)
    await breaker._record_failure()
    breaker._last_failure_time -= breaker.recovery_timeout
    probe = GatewayService.stream_upstream(URL, {"model": "m"}, {}, concurrency_key=key)
    try:
        assert b'"ok"' in await anext(probe)
        assert b"circuit breaker" in await _stream(key)
    finally:
        await probe.aclose()
    assert b'"ok"' in await _stream(key)
    assert breaker.state == CircuitState.CLOSED
