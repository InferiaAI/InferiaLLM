"""Exercise the chat path and the shared multimodal preference lookup."""

from unittest.mock import AsyncMock

import pytest
from fastapi import BackgroundTasks

from inference.core.handlers import completion
from inference.core.pipeline import Pipeline, RequestContext


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "preference",
    [
        {},
        {"log_payloads": None},
        {"log_payloads": "false"},
        {"log_payloads": False},
        {"log_payloads": True},
    ],
)
async def test_send_payload_only_with_explicit_opt_in(monkeypatch, preference):
    context = {
        "deployment": {"id": "dep", "endpoint": "http://engine.test", "engine": "vllm"},
        "user_id_context": "apikey:key",
        "org_id": "site",
        **preference,
    }
    service = completion.GatewayService
    monkeypatch.setattr(service, "resolve_context", AsyncMock(return_value=context))
    monkeypatch.setattr(
        service,
        "call_upstream",
        AsyncMock(return_value={"usage": {"prompt_tokens": 4}}),
    )
    monkeypatch.setattr(completion.extensions, "before_request", AsyncMock())
    client = completion.api_gateway_client
    for name in ("check_quota", "log_inference", "track_usage"):
        monkeypatch.setattr(client, name, AsyncMock())
    opted_in = preference.get("log_payloads") is True
    ctx = RequestContext(api_key="key", model="test")
    assert not ctx.log_payloads
    await Pipeline.resolve_context(ctx)
    assert ctx.log_payloads is opted_in

    body = {"model": "test", "messages": [{"role": "user", "content": "private"}]}
    tasks = BackgroundTasks()
    await completion.CompletionHandler.handle("key", body, tasks)
    await tasks()
    logged = client.log_inference.await_args.kwargs
    assert logged["request_payload"] == (body if opted_in else None)
    assert logged["prompt_tokens"] == 4
    client.track_usage.assert_awaited_once()
