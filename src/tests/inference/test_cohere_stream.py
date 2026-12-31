"""Cohere v1 fixtures follow https://docs.cohere.com/v1/reference/chat-stream."""

import json
import time

import httpx
import pytest

from inference.core.handlers import completion
from inference.core.providers import get_adapter
from inference.core.providers.engines.text import ComputeAdapter
from inference.core.service import GatewayService
from inference.core.stream_processor import StreamProcessor


def wire(reason="COMPLETE", sse=False):
    events = [
        {"event_type": "stream-start", "generation_id": "gen-1"},
        {"event_type": "text-generation", "text": "Café "},
        {"event_type": "citation-generation", "citation": "private citation"},
        {"event_type": "text-generation", "text": "☕"},
        {
            "event_type": "stream-end",
            "finish_reason": reason,
            "response": {
                "text": "Café ☕",
                "meta": {
                    "tokens": {"input_tokens": 42, "output_tokens": 7},
                    "billed_units": {"input_tokens": 3, "output_tokens": 4},
                },
            },
        },
    ]
    prefix, separator = ("data:", "\r\n\r\n") if sse else ("", "\r\n")
    return separator.join(
        prefix + json.dumps(e, ensure_ascii=False) for e in events
    ).encode()


class ByteStream(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        for i in range(len(self.data)):
            yield self.data[i : i + 1]


async def run(monkeypatch, data, include_usage=None):
    seen = {}
    logged = {}

    async def log(**kwargs):
        logged.update(kwargs)

    def upstream(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, stream=ByteStream(data))

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:

        async def checked(url, *_):
            return url, client

        monkeypatch.setattr(GatewayService, "_checked_url", checked)
        monkeypatch.setattr(completion.RequestLogger, "log", log)
        monkeypatch.setattr(StreamProcessor, "_get_encoder", lambda *_: None)
        adapter = get_adapter("cohere")
        body = {
            "model": "command",
            "stream": True,
            "messages": [
                {"role": "user", "content": "one"},
                {"role": "assistant", "content": "two"},
                {"role": "user", "content": "three"},
            ],
        }
        if include_usage is not None:
            body["stream_options"] = {"include_usage": include_usage}
        response = completion.CompletionHandler._handle_streaming(
            "https://cohere.example/v1/chat",
            body,
            adapter.get_headers("test"),
            "cohere",
            adapter,
            "dep",
            "user",
            "public-name",
            {},
            time.time(),
            None,
            [],
            False,
            None,
            "cohere-test",
        )
        output = b"".join([chunk async for chunk in response.body_iterator]).decode()
        await completion.drain_stream_accounting()
    assert seen["url"] == "https://cohere.example/v1/chat"
    assert seen["body"] == {
        "model": "command",
        "stream": True,
        "message": "three",
        "chat_history": [
            {"role": "USER", "message": "one"},
            {"role": "CHATBOT", "message": "two"},
        ],
    }
    assert "private" not in output
    assert output.endswith("data: [DONE]\n\n")
    assert output.count("[DONE]") == 1
    frames = output.split("\n\n")[:-2]
    assert all(frame.startswith("data: ") for frame in frames)
    return [json.loads(frame[6:]) for frame in frames], logged


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sse,include_usage,reason,expected",
    [
        (False, True, "COMPLETE", "stop"),
        (False, False, "MAX_TOKENS", "length"),
        (True, None, "ERROR_TOXIC", "content_filter"),
    ],
)
async def test_chat_stream(monkeypatch, sse, include_usage, reason, expected):
    events, logged = await run(monkeypatch, wire(reason, sse), include_usage)
    assert {e["model"] for e in events} == {"public-name"}
    assert {e["id"] for e in events} == {"gen-1"}
    assert {e["object"] for e in events} == {"chat.completion.chunk"}
    assert len({e["created"] for e in events}) == 1 and events[0]["created"] > 0
    if include_usage:
        usage = events.pop()
        assert usage["choices"] == []
        assert usage["usage"] == {
            "prompt_tokens": 42,
            "completion_tokens": 7,
            "total_tokens": 49,
        }
    assert [e["choices"][0]["delta"] for e in events] == [
        {"role": "assistant"},
        {"content": "Café "},
        {"content": "☕"},
        {},
    ]
    assert events[-1]["choices"][0]["finish_reason"] == expected
    assert logged["prompt_tokens"] == 42 and logged["completion_tokens"] == 7
    assert logged["ttft_ms"] is not None and logged["status_code"] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [wire("ERROR"), wire()[:-8], b'{"error":"private"}'])
async def test_stream_errors_are_sanitized_and_logged(monkeypatch, data):
    events, logged = await run(monkeypatch, data)
    assert events[-1]["error"]["type"] == "upstream_error"
    assert logged["status_code"] == 502


@pytest.mark.parametrize("engine", ["cohere", "anthropic"])
def test_standard_response_uses_current_timestamp(engine):
    start = int(time.time())
    response = get_adapter(engine).transform_response({})
    assert start <= response["created"] <= int(time.time())


def test_sglang_has_a_registered_compute_adapter(caplog, monkeypatch):
    from inference.core.providers import registry

    monkeypatch.setattr(registry, "_ADAPTER_CACHE", {})
    for engine in registry.TEXT_INFERENCE_ENGINES:
        assert isinstance(get_adapter(engine.upper()), ComputeAdapter)
    assert "sglang" in registry.TEXT_INFERENCE_ENGINES
    assert "Unknown engine" not in caplog.text
