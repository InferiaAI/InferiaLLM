"""Check the actual outbound JSON for the private OpenAI-compatible chat route."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from inference.app import app
from inference.client import api_gateway_client
from inference.core.request_logger import RequestLogger
from inference.core.service import GatewayService, http_client


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["vllm", "openai"])
@pytest.mark.parametrize("stream", [False, True])
async def test_forwards_json_object_while_resolving_model_alias(
    monkeypatch, engine, stream
):
    context = {
        "deployment": {
            "id": "chat",
            "engine": engine,
            "endpoint": "https://engine.test",
            "inference_model": "underlying-model",
        },
        "user_id_context": "user",
        "org_id": "org",
    }
    monkeypatch.setattr(
        GatewayService, "resolve_context", AsyncMock(return_value=context)
    )
    monkeypatch.setattr(api_gateway_client, "check_quota", AsyncMock())
    monkeypatch.setattr(RequestLogger, "log", AsyncMock())
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        usage = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}
        if stream:
            event = {
                "choices": [{"index": 0, "delta": {"content": "{}"}}],
                "usage": usage,
            }
            data = f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode()
            return httpx.Response(200, stream=httpx.ByteStream(data))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "{}"}}], "usage": usage}
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as engine_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as client,
    ):
        monkeypatch.setattr(http_client, "get_client", lambda **_: engine_client)
        result = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer test"},
            json={
                "model": "alias",
                "stream": stream,
                "messages": [
                    {"role": "user", "content": "Return an empty JSON object"}
                ],
                "response_format": {"type": "json_object"},
            },
        )
    assert result.status_code == 200 and '"error"' not in result.text
    assert len(sent) == 1 and sent[0]["model"] == "underlying-model"
    assert sent[0]["response_format"] == {"type": "json_object"}
    assert sent[0]["stream"] is stream
