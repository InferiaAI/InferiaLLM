"""Document route contracts through ASGI and simulated provider HTTP transport."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from inference.app import app
from inference.client import api_gateway_client
from inference.config import settings
from inference.core.service import GatewayService

pytestmark = pytest.mark.asyncio

PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
OCR = {"model": "scan", "image": PIXEL}
RANK = {
    "model": "rank",
    "query": "private query",
    "documents": ["private first", "private second", "private third"],
    "top_n": 2,
}


@pytest.fixture
def gateway(monkeypatch):
    sent = []
    deployment = {
        "id": "dep-document",
        "engine": "openai",
        "inference_model": "team/model",
        "configuration": {"api_key": "provider-key"},
        "endpoint": "https://provider.test/v1",
    }
    resolve = AsyncMock(
        return_value={
            "valid": True,
            "deployment": deployment,
            "org_id": "org",
            "user_id_context": "apikey:user",
            "log_payloads": True,
        }
    )
    state = SimpleNamespace(
        deployment=deployment,
        resolve=resolve,
        sent=sent,
        quota=AsyncMock(),
        usage=AsyncMock(),
        logs=AsyncMock(),
        extension=AsyncMock(),
        reply=httpx.Response(200, json={}),
    )

    def handle(request):
        sent.append(request)
        return state.reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(settings, "envoy_url", None)
    monkeypatch.setattr(settings, "external_proxy_url", None)
    monkeypatch.setattr(GatewayService, "resolve_context", resolve)
    monkeypatch.setattr(api_gateway_client, "check_quota", state.quota)
    monkeypatch.setattr(api_gateway_client, "track_usage", state.usage)
    monkeypatch.setattr(api_gateway_client, "log_inference", state.logs)
    monkeypatch.setattr("common.extensions.before_request", state.extension)
    monkeypatch.setattr("inference.core.service.check_resolved_host", AsyncMock())
    monkeypatch.setattr("inference.core.service.http_client.get_client", lambda **kw: client)
    return state


async def post(path, payload, headers=None):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.post(
            "/v1/" + path,
            json=payload,
            headers={"Authorization": "Bearer client-key"} if headers is None else headers,
        )


@pytest.mark.parametrize("source", [PIXEL, "data:image/png;base64," + PIXEL])
async def test_ocr_uses_only_the_deployed_model_and_never_logs_document_or_result(
    gateway, source, caplog
):
    gateway.reply = httpx.Response(
        200,
        json={
            "model": "team/model",
            "choices": [
                {"message": {"content": "Private receipt\nTotal 245"}, "finish_reason": "stop"}
            ],
            "usage": {"completion_tokens": 6, "prompt_tokens": 42},
        },
    )
    response = await post("ocr", {**OCR, "image": source, "max_tokens": 75})
    assert response.json() == {
        "model": "scan",
        "text": "Private receipt\nTotal 245",
        "truncated": False,
        "usage": {"prompt_tokens": 42, "completion_tokens": 6, "total_tokens": 48},
    }
    gateway.resolve.assert_awaited_once_with(
        "client-key", "scan", model_type="inference", sandbox=False
    )
    gateway.quota.assert_awaited_once_with("apikey:user", "scan")
    (sent,) = gateway.sent
    assert str(sent.url) == "https://provider.test/v1/chat/completions"
    assert sent.headers["Authorization"] == "Bearer provider-key"
    wire = json.loads(sent.content)
    assert wire["model"] == "team/model" and wire["max_tokens"] == 75 and wire["stream"] is False
    instruction, image = wire["messages"][0]["content"]
    assert image["image_url"]["url"] == "data:image/png;base64," + PIXEL
    log = gateway.logs.await_args.kwargs
    assert log["request_payload"] is None and log["request_type"] == "ocr"
    assert log["completion_tokens"] == 6 and log["model"] == "scan"
    observed = str(
        [
            gateway.logs.await_args,
            gateway.extension.await_args,
            gateway.usage.await_args,
            caplog.text,
        ]
    )
    for sensitive in (PIXEL, "Private receipt", instruction["text"], "provider-key"):
        assert sensitive not in observed


@pytest.mark.parametrize("reason, length", [("stop", 16385), ("length", 10)])
async def test_ocr_reports_truncation_without_usage(gateway, reason, length):
    gateway.deployment.update(engine="vllm", pool_id="p", inference_token="worker-key")
    gateway.reply = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"content": [{"type": "text", "text": "a" * length}]},
                    "finish_reason": reason,
                }
            ]
        },
    )
    result = await post("ocr", OCR)
    assert result.status_code == 200
    assert result.json()["truncated"] and len(result.json()["text"]) == min(16384, length)
    assert result.json()["usage"]["total_tokens"] == 0
    (sent,) = gateway.sent
    assert sent.headers["authorization"] == "Bearer worker-key"
    assert sent.headers["X-Inferia-Deployment-Id"] == "dep-document"
    assert json.loads(sent.content)["max_tokens"] == 2048


@pytest.mark.parametrize(
    "endpoint",
    ["https://provider.test", "https://provider.test/v1/", "https://provider.test/v1/rerank"],
)
async def test_rerank_returns_sorted_original_indices_without_documents(gateway, endpoint):
    gateway.deployment.update(endpoint=endpoint)
    gateway.reply = httpx.Response(
        200,
        json={
            "model": "provider-internal-name",
            "results": [
                {"index": 2, "relevance_score": -0.8, "document": {"text": "private third"}},
                {"index": 0, "relevance_score": 1.5},
            ],
            "usage": {"input_tokens": 18},
        },
    )
    result = await post("rerank", RANK)
    gateway.resolve.assert_awaited_once_with(
        "client-key", "rank", model_type="rerank", sandbox=False
    )
    (sent,) = gateway.sent
    assert str(sent.url) == "https://provider.test/v1/rerank"
    assert json.loads(sent.content) == {**RANK, "model": "team/model"}
    assert result.json() == {
        "model": "rank",
        "results": [
            {"index": 0, "relevance_score": 1.5},
            {"index": 2, "relevance_score": -0.8},
        ],
    }
    log = gateway.logs.await_args.kwargs
    assert log["request_type"] == "rerank" and log["request_payload"] is None
    assert "private" not in str(
        [gateway.logs.await_args, gateway.extension.await_args, gateway.usage.await_args]
    )
    assert gateway.usage.await_args.args[-1]["input_count"] == 3
    assert gateway.usage.await_args.args[-1]["prompt_tokens"] == 18


async def test_rerank_defaults_to_all_documents_for_a_worker(gateway):
    gateway.deployment.update(engine="vllm", pool_id="p", inference_token="worker-key")
    gateway.reply = httpx.Response(
        200, json={"results": [{"index": i, "relevance_score": i} for i in range(3)]}
    )
    result = await post("rerank", {k: v for k, v in RANK.items() if k != "top_n"})
    assert [r["index"] for r in result.json()["results"]] == [2, 1, 0]
    (sent,) = gateway.sent
    assert sent.url.path == "/v1/rerank" and json.loads(sent.content)["top_n"] == 3
    assert sent.headers["authorization"] == "Bearer worker-key"


@pytest.mark.parametrize(
    "fields",
    [
        {"prompt": "override"},
        {"max_tokens": True},
        {"max_tokens": 4097},
        {"image": "https://untrusted.test/image.png"},
        {"image": "data:image/jpeg;base64," + PIXEL},
        {"image": "file:///path"},
        {"image": "Zm9v"},
    ],
)
async def test_ocr_rejects_non_image_data_and_overrides(gateway, fields):
    result = await post("ocr", {**OCR, **fields})
    assert result.status_code == 400 and not gateway.sent


@pytest.mark.parametrize(
    "fields",
    [
        {"documents": []},
        {"documents": ["text"]},
        {"documents": ["text", " "]},
        {"documents": ["x"] * 101},
        {"documents": ["x" * 8193, "x"]},
        {"documents": ["x" * 8192] * 17},
        {"documents": ["text", {"url": "ignored"}]},
        {"query": ""},
        {"query": "x" * 4097},
        {"top_n": True},
        {"top_n": 0},
        {"endpoint": "https://untrusted.test"},
        {"return_documents": True},
    ],
)
async def test_rerank_rejects_out_of_contract_requests(gateway, fields):
    result = await post("rerank", {**RANK, **fields})
    assert result.status_code == 400 and not gateway.sent


@pytest.mark.parametrize(
    "index,score", [(0, 2), (3, 1), (-1, 1), (True, 1), (1, None), (1, True), (1, 10**350)]
)
async def test_provider_cannot_substitute_documents_or_malformed_scores(gateway, index, score):
    gateway.reply = httpx.Response(
        200,
        json={
            "results": [
                {"index": 0, "relevance_score": 1},
                {"index": index, "relevance_score": score},
            ]
        },
    )
    result = await post("rerank", RANK)
    assert result.status_code == 502
    assert gateway.logs.await_args.kwargs["status_code"] == 502
    gateway.usage.assert_not_awaited()


@pytest.mark.parametrize("path,body", [("ocr", OCR), ("rerank", RANK)])
async def test_no_forwarding_without_auth_rate_or_quota_admission(gateway, monkeypatch, path, body):
    assert (await post(path, body, {})).status_code == 401
    gateway.resolve.assert_not_awaited()
    gateway.resolve.return_value["rate_limit_config"] = {"rpm": 10}
    limiter = Mock(return_value=(False, 1))
    monkeypatch.setattr("inference.core.pipeline.rate_limiter.check_limit", limiter)
    assert (await post(path, body)).status_code == 429
    gateway.quota.assert_not_awaited()
    limiter.return_value = (True, 0)
    gateway.quota.side_effect = HTTPException(403, "Quota exhausted")
    assert (await post(path, body)).status_code == 403
    assert not gateway.sent


async def test_ocr_rejects_overlarge_files_and_bad_provider_results(gateway, monkeypatch):
    monkeypatch.setattr("inference.core.handlers.documents._MAX_IMAGE_BYTES", 10)
    assert (await post("ocr", OCR)).status_code == 413
    assert not gateway.sent
    monkeypatch.setattr("inference.core.handlers.documents._MAX_IMAGE_BYTES", 1024)
    for reply in (
        httpx.Response(200, content=b"x" * ((2 << 20) + 1)),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    ):
        gateway.reply = reply
        assert (await post("ocr", OCR)).status_code == 502
    gateway.usage.assert_not_awaited()


@pytest.mark.parametrize("path,body", [("ocr", OCR), ("rerank", RANK)])
async def test_policy_refusal_and_provider_failure_keep_document_private(gateway, path, body):
    gateway.extension.side_effect = HTTPException(403, "Policy denied this operation")
    assert (await post(path, body)).status_code == 403
    assert not gateway.sent
    gateway.extension.side_effect = None
    gateway.reply = httpx.Response(422, json={"error": body})
    response = await post(path, body)
    assert response.status_code == 422
    sensitive = body.get("image") or body["query"]
    assert sensitive not in response.text and sensitive not in str(gateway.logs.mock_calls)
    gateway.usage.assert_not_awaited()


async def test_pooling_token_total_is_counted_as_input_and_result_is_private(gateway):
    gateway.reply = httpx.Response(
        200,
        json={
            "results": [{"index": 1, "relevance_score": 0.5}],
            "usage": {"total_tokens": 84},
        },
    )
    response = await post("rerank", {**RANK, "top_n": 1})
    assert response.headers["cache-control"] == "no-store"
    assert gateway.usage.await_args.args[-1]["prompt_tokens"] == 84
