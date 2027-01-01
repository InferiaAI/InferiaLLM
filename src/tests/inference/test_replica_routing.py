"""Completion routing against worker-shaped HTTP peers, with no GPU or network."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError

from common.replica_routing import RoutingSettings, replica_cluster, routing
from inference.core.handlers import completion
from inference.core.http_client import http_client
from inference.core.replica_routing import ReplicaRouter, _prefix
from inference.core.worker_routing import DEPLOYMENT_ID_HEADER, ROUTE_CLUSTER_HEADER


def _deployment():
    return {
        "id": "parent", "pool_id": "pool", "engine": "vllm",
        "inference_model": "real-model", "inference_token": "worker-credential",
        "endpoint": "http://parent.test:8080",
        "worker_replicas": [
            {"id": name, "node_id": f"node-{name}", "endpoint": f"http://{name}.test:8080"}
            for name in ("parent", "child")
        ],
    }


def _body(stream=False):
    return {
        "model": "alias", "cache_salt": "unchecked-client-salt", "stream": stream,
        "messages": [{"role": "system", "content": "template" * 100}],
    }


@pytest.fixture
def router(monkeypatch):
    monkeypatch.setattr(routing, "worker_routing", "prefix")
    monkeypatch.setattr(routing, "prefix_load_skew", 0)
    monkeypatch.setattr(routing, "prefix_chars", 512)
    router = ReplicaRouter()
    monkeypatch.setattr(completion, "replica_router", router)
    return router


def test_prefix_extraction_is_bounded_and_skips_nontext():
    body = _body()
    key = _prefix(body["messages"])
    assert key
    body["messages"][0]["content"] += "z" * 1000000
    assert _prefix(body["messages"]) == key
    for content in ["short", None, [{"type": "image"}]]:
        assert _prefix([{"role": "user", "content": content}]) is None


def test_bad_config_fails_early(monkeypatch):
    monkeypatch.setenv("INFERIA_WORKER_ROUTING", "guess")
    with pytest.raises(ValidationError):
        RoutingSettings()
    monkeypatch.setenv("INFERIA_WORKER_ROUTING", "prefix")
    monkeypatch.setenv("INFERIA_PREFIX_CHARS", "10000000")
    with pytest.raises(ValidationError):
        RoutingSettings()


@pytest.mark.asyncio
async def test_messages_disconnect_closes_source():
    from inference.core.handlers.messages import MessagesHandler, surface

    closed = []

    async def source():
        try:
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
        finally:
            closed.append(True)

    stream = MessagesHandler._translate_stream(source(), surface.StreamTranslator(model="test"))
    await anext(stream)
    await stream.aclose()
    assert closed


@pytest.mark.asyncio
async def test_permutation_invariant_affinity_and_tenant_salt(router):
    d = _deployment()
    one, two, other = _body(), _body(), _body()
    headers = {}
    target, state = await router.route(d, "org", one, headers, None)
    d["worker_replicas"].reverse()
    two["messages"].append({"role": "user", "content": "tail"})
    assert await router.route(d, "org", two, {}, None) == (target, state)
    await router.route(d, "other", other, {}, None)
    assert one["cache_salt"] == two["cache_salt"] != other["cache_salt"]
    assert one["cache_salt"] != "unchecked-client-salt"
    assert set(headers) == {DEPLOYMENT_ID_HEADER}
    assert target == f"http://{headers[DEPLOYMENT_ID_HEADER]}.test:8080"
    assert len(router.workers) == 2


@pytest.mark.asyncio
async def test_never_falls_back_to_unrelated_or_unhealthy_workers(router):
    d = _deployment()
    for _ in range(2):
        _, state = await router.route(d, "org", _body(), {}, None)
        await state.breaker._record_failure()
    with pytest.raises(HTTPException) as e:
        await router.route(d, "org", _body(), {}, None)
    assert e.value.status_code == 503
    state.breaker._last_failure_time -= 11
    assert (await router.route(d, "org", _body(), {}, None))[1] is state
    del d["worker_replicas"]
    with pytest.raises(HTTPException):
        await router.route(d, "org", _body(), {}, None)


@pytest.mark.asyncio
async def test_external_and_disabled_paths_are_unchanged(router, monkeypatch):
    d, body, headers = _deployment(), _body(), {}
    for change in [{"engine": "openai"}, {"inference_token": None}]:
        assert await router.route({**d, **change}, "org", body, headers, None) is None
    monkeypatch.setattr(routing, "worker_routing", "default")
    assert await router.route(d, "org", body, headers, None) is None
    assert body == _body() and not headers


@pytest.fixture
def handlers(router, monkeypatch):
    context = {
        "deployment": _deployment(), "org_id": "org", "user_id_context": "user",
    }
    monkeypatch.setattr(completion.settings, "envoy_url", None)
    monkeypatch.setattr(completion.GatewayService, "resolve_context", AsyncMock(return_value=context))
    monkeypatch.setattr(completion.api_gateway_client, "check_quota", AsyncMock())
    monkeypatch.setattr(completion.RequestLogger, "log", AsyncMock())
    monkeypatch.setattr(completion.extensions, "before_request", AsyncMock())
    return context["deployment"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_external_proxy_always_uses_openai_wire_format(handlers, monkeypatch, stream):
    handlers.update(engine="anthropic", pool_id=None, inference_token=None,
                    configuration={"api_key": "router-token"})
    monkeypatch.setattr(completion.settings, "external_proxy_url", "https://router.test/v1")
    seen = []

    async def chunks():
        yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
        yield b'data: [DONE]\n\n'

    def serve(request):
        seen.append(request)
        if stream:
            return httpx.Response(200, content=chunks())
        return httpx.Response(200, json={"model": "real-model"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        monkeypatch.setattr(http_client, "get_client", lambda **kw: client)
        body = _body(stream)
        del body["cache_salt"]
        response = await completion.CompletionHandler.handle("key", body, BackgroundTasks())
        if stream:
            assert b"ok" in b"".join([chunk async for chunk in response.body_iterator])
            await asyncio.sleep(0)
        else:
            assert response == {"model": "alias"}
    request, = seen
    assert str(request.url) == "https://router.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer router-token"
    assert DEPLOYMENT_ID_HEADER not in request.headers
    assert json.loads(request.content)["messages"] == body["messages"]
    assert "cache_salt" not in json.loads(request.content)


@pytest.mark.asyncio
async def test_disconnect_during_send_releases_admission_and_worker(handlers, router, monkeypatch):
    from inference.core import service
    from inference.core.concurrency_limiter import UpstreamConcurrencyLimiter

    limiter = UpstreamConcurrencyLimiter()
    limiter._per_deployment_limit = 1
    limiter._max_queued = 0
    monkeypatch.setattr(service, "upstream_concurrency_limiter", limiter)

    async def chunks():
        yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'

    async def disconnect_after_token(message):
        if message["type"] == "http.response.body":
            with pytest.raises(HTTPException) as e:
                async with limiter.limit("parent"):
                    pytest.fail("stream released the parent deployment too early")
            assert e.value.status_code == 429
            raise asyncio.CancelledError

    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=chunks()))
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(http_client, "get_client", lambda: client)
        response = await completion.CompletionHandler.handle("key", _body(True), BackgroundTasks())
        with pytest.raises(asyncio.CancelledError):
            await response.stream_response(disconnect_after_token)
        assert all(s.active == 0 for s in router.workers.values())
        async with limiter.limit("parent"):
            pass
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_live_stream_spills_over_and_releases_on_disconnect(handlers, router, monkeypatch):
    calls = []
    closed = []

    class WorkerStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            closed.append(True)

    def serve(request):
        deployment_id = request.headers[DEPLOYMENT_ID_HEADER]
        calls.append(deployment_id)
        assert request.url.host == f"{deployment_id}.test"
        assert request.headers["Authorization"] == "Bearer worker-credential"
        payload = json.loads(request.content)
        assert payload["cache_salt"] != "unchecked-client-salt"
        assert payload["model"] == "real-model"
        if payload["stream"]:
            return httpx.Response(200, stream=WorkerStream())
        return httpx.Response(200, json={"model": "real-model"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        monkeypatch.setattr(http_client, "get_client", lambda: client)
        call = completion.CompletionHandler.handle
        body = _body(stream=True)
        response = await call("key", body, BackgroundTasks())
        assert b"ok" in await anext(response.body_iterator)
        assert sum(s.active for s in router.workers.values()) == 1
        assert await call("key", _body(), BackgroundTasks()) == {"model": "alias"}
        assert calls[1] != calls[0]
        await response.body_iterator.aclose()
        await asyncio.sleep(0)
        assert closed and all(s.active == 0 for s in router.workers.values())
        await call("key", _body(), BackgroundTasks())
        assert calls[2] == calls[0]
        assert handlers == _deployment() and body == _body(stream=True)
        assert completion.RequestLogger.log.await_args.kwargs["status_code"] == 499


@pytest.mark.asyncio
async def test_no_replay_on_midstream_failure_and_next_call_uses_other_replica(
    handlers, router, monkeypatch,
):
    calls = []
    monkeypatch.setattr(completion.settings, "envoy_url", "http://envoy.test:10000")

    async def broken():
        yield b'data: {"choices":[{"delta":{"content":"once"}}]}\n\n'
        raise httpx.ReadError("dropped")

    def serve(request):
        deployment = request.headers[DEPLOYMENT_ID_HEADER]
        calls.append(deployment)
        assert request.url.host == "envoy.test"
        assert request.headers[ROUTE_CLUSTER_HEADER] == replica_cluster(deployment, f"node-{deployment}")
        if len(calls) == 1:
            return httpx.Response(200, content=broken())
        return httpx.Response(200, json={"model": "real-model"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        monkeypatch.setattr(http_client, "get_client", lambda: client)
        call = completion.CompletionHandler.handle
        response = await call("key", _body(stream=True), BackgroundTasks())
        out = b"".join([chunk async for chunk in response.body_iterator])
        assert b"once" in out and b"connection failed" in out
        assert len(calls) == 1
        await call("key", _body(), BackgroundTasks())
        assert calls[0] != calls[1]
        assert all(s.active == 0 for s in router.workers.values())


@pytest.mark.asyncio
async def test_cache_scope_separates_accounts_on_one_deployment(router):
    salts = []
    for scope in (None, "1" * 64, "2" * 64, "1" * 64):
        payload = _body()
        await router.route(_deployment(), "org", payload, {}, None, cache_scope=scope)
        salts.append(payload["cache_salt"])
    assert len(set(salts)) == 3
    assert salts[1] == salts[3] and salts[1] != "1" * 64


@pytest.mark.asyncio
async def test_cancelled_waiter_consumes_no_tokens_or_worker_slots(handlers, router, monkeypatch):
    from inference.core import service
    from inference.core.concurrency_limiter import UpstreamConcurrencyLimiter

    limiter = UpstreamConcurrencyLimiter()
    limiter._per_deployment_limit = 1
    monkeypatch.setattr(service, "upstream_concurrency_limiter", limiter)
    async with limiter.limit("parent"):
        response = await completion.CompletionHandler.handle("key", _body(True), BackgroundTasks())
        waiter = asyncio.create_task(anext(response.body_iterator))
        async with asyncio.timeout(2):
            while not limiter._queued:
                await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await completion.drain_stream_accounting()
    log = completion.RequestLogger.log.await_args.kwargs
    assert log["status_code"] == 499 and log["prompt_tokens"] == log["completion_tokens"] == 0
    assert limiter._queued == 0 and all(state.active == 0 for state in router.workers.values())
