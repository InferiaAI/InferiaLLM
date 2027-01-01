"""The response path must record failures even when FastAPI replaces a response."""

import time
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from inference.app import app
from inference.client import api_gateway_client
from inference.core import request_logger
from inference.core.service import GatewayService

pytestmark = pytest.mark.asyncio


@pytest.fixture
def accounting(monkeypatch):
    gateway = AsyncMock()
    monkeypatch.setattr(request_logger, "api_gateway_client", gateway)
    monkeypatch.setattr(api_gateway_client, "check_quota", AsyncMock())
    return gateway


async def submit(monkeypatch, upstream, path="chat/completions", engine="vllm"):
    context = {
        "deployment": {
            "id": "dep",
            "engine": engine,
            "endpoint": "https://engine.test",
        },
        "user_id_context": "user",
        "org_id": "org",
        "log_payloads": True,
    }
    monkeypatch.setattr(
        GatewayService, "resolve_context", AsyncMock(return_value=context)
    )
    monkeypatch.setattr(GatewayService, "call_upstream", upstream)
    monkeypatch.setattr(GatewayService, "call_upstream_raw", upstream)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        return await client.post(
            f"/v1/{path}",
            headers={"Authorization": "Bearer test"},
            json={
                "model": "public",
                "messages": [{"role": "user", "content": "private"}],
                "prompt": "private",
                "input": "private",
            },
        )


@pytest.mark.parametrize(
    "path,engine,status",
    [
        ("chat/completions", "vllm", 429),
        ("chat/completions", "vllm", 502),
        ("embeddings", "infinity", 502),
        ("audio/speech", "speaches", 502),
        ("images/generations", "inferia-diffusion", 502),
        ("videos/generations", "inferia-diffusion", 502),
    ],
)
async def test_failed_response_logged_once_without_usage(
    monkeypatch, accounting, path, engine, status
):
    failure = HTTPException(status, "private error", headers={"Retry-After": "4"})
    response = await submit(monkeypatch, AsyncMock(side_effect=failure), path, engine)
    assert response.status_code == status
    assert response.headers["Retry-After"] == "4"
    accounting.log_inference.assert_awaited_once()
    record = accounting.log_inference.await_args.kwargs
    assert record["status_code"] == status
    assert record["deployment_id"] == "dep"
    assert record["request_payload"] is None
    assert record["error_message"] == "Inference request failed"
    assert record["total_tokens"] == 0
    accounting.track_usage.assert_not_awaited()


async def test_writer_failure_preserves_original_exception(monkeypatch, accounting):
    accounting.log_inference.side_effect = RuntimeError("writer is busy")
    upstream = AsyncMock(side_effect=HTTPException(429, "Retry shortly"))
    response = await submit(monkeypatch, upstream)
    assert response.status_code == 429
    assert response.json()["detail"] == "Retry shortly"
    accounting.log_inference.assert_awaited_once()
    accounting.track_usage.assert_not_awaited()


async def test_success_still_records_usage_once(monkeypatch, accounting):
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    upstream = AsyncMock(return_value={"choices": [], "usage": usage})
    response = await submit(monkeypatch, upstream)
    assert response.status_code == 200
    accounting.log_inference.assert_awaited_once()
    accounting.track_usage.assert_awaited_once_with("user", "public", usage)


async def test_partial_stream_retains_usage(accounting):
    await request_logger.RequestLogger.log(
        deployment_id="dep",
        user_id="user",
        model="public",
        request_payload={},
        start_time=time.time(),
        request_type="llm",
        applied_policies=[],
        log_payloads=False,
        status_code=502,
        is_streaming=True,
        prompt_tokens=3,
        completion_tokens=2,
    )
    accounting.log_inference.assert_awaited_once()
    accounting.track_usage.assert_awaited_once_with(
        "user",
        "public",
        {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    )
