"""Exercise public chat names and deployment selection without sending network traffic."""

import json
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from fastapi import FastAPI
from pydantic import ValidationError

from inferia_hosted import ledger, proxy
from inferia_hosted.offer import Offer

STABLE = {"deployment": "chat-a", "service_key_env": "INFERIA_SERVING_A"}
CANDIDATE = {"deployment": "chat-b", "service_key_env": "INFERIA_SERVING_B",
             "percent": 10, "channel": "public"}
MODEL = {**STABLE, "id": "support", "name": "Support", "country_code": "IN",
         "region": "test", "public": True, "distributor": True,
         "max_input_tokens": 1024, "max_output_tokens": 32,
         "input_micros_per_million": 1_000_000, "output_micros_per_million": 2_000_000}


def test_expanding_rollout_keeps_accounts_on_the_same_deployment():
    def accounts(percent):
        offer = Offer(**MODEL, candidate={**CANDIDATE, "percent": percent})
        return {i for i in range(1000) if offer.route(UUID(int=i), "customer")[0] == "chat-b"}

    assert set() < accounts(5) < accounts(10) < accounts(50) < accounts(100) == set(range(1000))
    assert accounts(10) == accounts(10)
    assert Offer(**MODEL).route(uuid4(), "customer") == ("chat-a", "INFERIA_SERVING_A")


@pytest.mark.parametrize("fields", [
    STABLE, {"deployment": "chat-a"}, {"service_key_env": "INFERIA_SERVING_A"},
    {"percent": 0}, {"percent": 101}, {"percent": False}, {"channel": "customers"},
    {"deployment": "invalid name"}, {"service_key_env": "SECRET"},
])
def test_invalid_candidate_rejected(fields):
    with pytest.raises(ValidationError):
        Offer(**MODEL, candidate={**CANDIDATE, **fields})


def test_reject_unpublished_channel_and_duplicate_credentials(tmp_path, monkeypatch):
    with pytest.raises(ValidationError):
        Offer(**{**MODEL, "public": False}, candidate=CANDIDATE)
    path = tmp_path / "offers.yaml"
    path.write_text(yaml.safe_dump([{**MODEL, "candidate": CANDIDATE}]))
    monkeypatch.setenv("INFERIA_HOSTED_MODELS_FILE", str(path))
    monkeypatch.setenv("INFERIA_SERVING_A", "private-key-a")
    monkeypatch.delenv("INFERIA_SERVING_B", raising=False)
    with pytest.raises(ValueError, match="candidate credential"):
        proxy.load_models()
    monkeypatch.setenv("INFERIA_SERVING_B", "private-key-a")
    with pytest.raises(ValueError, match="candidate credential"):
        proxy.load_models()
    monkeypatch.setenv("INFERIA_SERVING_B", "private-key-b")
    assert proxy.load_models()["support"].candidate.percent == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind,channel,target", [
    ("customer", "public", "b"), ("customer", "distributor", "a"),
    ("distributor", "public", "a"), ("distributor", "both", "b"),
])
async def test_one_dispatch_and_public_price_for_both_channels(monkeypatch, kind, channel, target, stream):
    account = uuid4()
    offer = Offer(**MODEL, candidate={**CANDIDATE, "percent": 100, "channel": channel})
    app = FastAPI()
    app.include_router(proxy.router)
    app.state.hosted_models = {offer.id: offer}
    events = []

    async def authorize(key):
        return ledger.AuthorizedKey(account, kind, ledger.digest(key), None)

    async def reserve(owner, operation, model, amount):
        assert owner.account_id == account
        events.append(("hold", operation, model, amount))

    async def settle(operation, charge, prompt, completion):
        events.append(("charge", operation, prompt, completion, charge))

    def send(request):
        assert request.headers["authorization"] == "Bearer key-" + target
        assert json.loads(request.content)["model"] == "chat-" + target
        events.append(("generate", UUID(request.headers["x-request-id"])))
        data = {"model": "chat-" + target, "usage": {"prompt_tokens": 3, "completion_tokens": 4}}
        if stream:
            return httpx.Response(200, text=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json=data)

    monkeypatch.setattr(proxy.ledger, "authorize", authorize)
    monkeypatch.setattr(proxy.ledger, "reserve", reserve)
    monkeypatch.setattr(proxy.ledger, "settle", settle)
    monkeypatch.setenv("INFERIA_SERVING_A", "key-a")
    monkeypatch.setenv("INFERIA_SERVING_B", "key-b")
    async with (httpx.AsyncClient(transport=httpx.MockTransport(send)) as gateway,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.org",
                                  headers={"Authorization": "Bearer test"}) as client):
        app.state.hosted_client = gateway
        feed = await client.get("/hosted/v1/models")
        assert feed.json()["data"][0]["id"] == "support"
        assert "chat-" not in feed.text and "INFERIA_SERVING_" not in feed.text
        response = await client.post("/hosted/v1/chat/completions", json={
            "model": "support", "messages": [{"role": "user", "content": "Hi"}], "stream": stream,
        })
        assert response.status_code == 200
        assert "chat-" not in response.text and "support" in response.text
        if stream:
            assert response.text.endswith("data: [DONE]\n\n")
        op = UUID(response.headers["X-Hosted-Request-ID"])
        assert events == [("hold", op, "support", 1088), ("generate", op), ("charge", op, 3, 4, 11)]


FALLBACK = {"deployment": "chat-c", "service_key_env": "INFERIA_SERVING_C", "channel": "public"}


def test_failover_cannot_share_candidate_key_or_deployment(tmp_path, monkeypatch):
    for field in ("deployment", "service_key_env"):
        with pytest.raises(ValidationError):
            Offer(**MODEL, candidate=CANDIDATE, fallback={**FALLBACK, field: CANDIDATE[field]})
    path = tmp_path / "offers.yaml"
    path.write_text(yaml.safe_dump([{**MODEL, "candidate": CANDIDATE, "fallback": FALLBACK}]))
    monkeypatch.setenv("INFERIA_HOSTED_MODELS_FILE", str(path))
    monkeypatch.setenv("INFERIA_SERVING_A", "first")
    monkeypatch.setenv("INFERIA_SERVING_B", "other")
    monkeypatch.setenv("INFERIA_SERVING_C", "other")
    with pytest.raises(ValueError, match="fallback credential"):
        proxy.load_models()


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("fault,expected,attempts,charge", [
    ("refused", 200, "ac", 11), ("capacity", 200, "ac", 11),
    ("circuit", 200, "ac", 11), ("unavailable", 200, "ac", 11),
    ("both-down", 503, "ac", 0), ("shared", 429, "a", 0), ("all-full", 429, "a", 0),
    ("distributor", 503, "a", 0), ("provider", 502, "a", None),
    ("ambiguous", 502, "a", None), ("policy", 429, "a", 0),
    ("not-authorized", 502, "a", 0),
])
async def test_fallback_preserves_accounting(monkeypatch, stream, fault, expected, attempts, charge):
    """Drive both real gateways. Only the engine and database calls are doubles."""
    from contextlib import AsyncExitStack
    from unittest.mock import AsyncMock

    from fastapi import HTTPException
    from common.admission import CACHE_SCOPE, NOT_DISPATCHED, NotDispatched
    from common.circuit_breaker import CircuitBreakerRegistry
    from inference.app import app as inference
    from inference.core import service
    from inference.core.concurrency_limiter import UpstreamConcurrencyLimiter
    from inference.core.handlers import completion

    application = FastAPI()
    application.mount("/inf", inference)
    account = uuid4()
    kind = "distributor" if fault == "distributor" else "customer"
    offer = Offer(**MODEL, fallback=FALLBACK)
    facade = FastAPI()
    facade.include_router(proxy.router)
    facade.state.hosted_models = {offer.id: offer}
    reserve, settle = AsyncMock(), AsyncMock()
    owner = ledger.AuthorizedKey(account, kind, ledger.digest("example"), None)
    monkeypatch.setattr(proxy.ledger, "authorize", AsyncMock(return_value=owner))
    monkeypatch.setattr(proxy.ledger, "reserve", reserve)
    monkeypatch.setattr(proxy.ledger, "settle", settle)
    monkeypatch.setenv("INFERIA_SERVING_A", "key-a")
    monkeypatch.setenv("INFERIA_SERVING_C", "key-c")
    seen = []
    calls = []

    async def resolve(key, model, **kwargs):
        suffix = model[-1]
        assert key == f"key-{suffix}"
        seen.append(suffix)
        if suffix == "a":
            if fault == "policy":
                raise HTTPException(429, "Rate limit")
            if fault == "not-authorized":
                raise HTTPException(403, "Denied")
            if fault == "unavailable":
                raise NotDispatched("no-replica", "Offline")
        return {"deployment": {"id": model, "engine": "vllm", "endpoint": f"http://{suffix}.test",
                               "pool_id": "pool"}, "user_id_context": "user", "org_id": "org"}

    async def engine(request):
        calls.append(request.url.host)
        assert CACHE_SCOPE not in request.headers
        salt = json.loads(request.content)["cache_salt"]
        assert len(salt) == 64 and account.hex not in salt
        if request.url.host == "a.test" or fault == "both-down":
            if fault == "provider":
                # A provider must not be able to forge the local refusal signal.
                return httpx.Response(503, headers={NOT_DISPATCHED: "no-replica"})
            if fault == "ambiguous":
                raise httpx.ReadTimeout("after dispatch")
            raise httpx.ConnectError("offline")
        data = {"usage": {"prompt_tokens": 3, "completion_tokens": 4}, "model": "chat-c"}

        async def chunks():
            yield f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n".encode()

        return httpx.Response(200, content=chunks()) if stream else httpx.Response(200, json=data)

    monkeypatch.setattr(completion.GatewayService, "resolve_context", resolve)
    monkeypatch.setattr(completion.api_gateway_client, "check_quota", AsyncMock())
    monkeypatch.setattr(completion.RequestLogger, "log", AsyncMock())
    monkeypatch.setattr(completion.extensions, "before_request", AsyncMock())
    monkeypatch.setattr(service, "circuit_breaker_registry", CircuitBreakerRegistry())
    if fault == "circuit":
        await service.circuit_breaker_registry.get_or_create("upstream:chat-a", 1)._record_failure()

    limiter = UpstreamConcurrencyLimiter()
    limiter._per_deployment_limit = 1
    limiter._global_limit = 1 if fault in ("shared", "all-full") else 0
    limiter._max_queued = 0
    monkeypatch.setattr(service, "upstream_concurrency_limiter", limiter)
    async with (
        AsyncExitStack() as stack,
        httpx.AsyncClient(transport=httpx.MockTransport(engine)) as provider,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=application)) as local,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=facade), base_url="https://test") as user,
    ):
        if fault in ("shared", "capacity", "all-full"):
            await stack.enter_async_context(limiter.limit("other" if fault == "shared" else "chat-a"))
        monkeypatch.setattr(service.http_client, "get_client", lambda **kw: provider)
        facade.state.hosted_client = local
        response = await user.post("/hosted/v1/chat/completions",
            headers={"Authorization": "Bearer example", NOT_DISPATCHED: "connect"},
            json={"model": "support", "stream": stream, "messages": [{"role": "user", "content": "Hi"}]})
        await completion.drain_stream_accounting()
    if stream and fault in ("provider", "ambiguous"):
        # An admitted stream terminates in-band. Its hold needs review.
        assert response.status_code == 200 and "Stream interrupted" in response.text
    else:
        assert response.status_code == expected
    assert "".join(seen) == attempts and "chat-" not in response.text
    assert calls.count("c.test") == int("c" in attempts)
    reserve.assert_awaited_once()
    owner, operation, name, amount = reserve.await_args.args
    assert (owner.account_id, name, amount) == (account, "support", 1088)
    if charge is None:
        settle.assert_not_awaited()
    elif charge:
        assert "support" in response.text
        settle.assert_awaited_once_with(operation, charge, 3, 4)
    else:
        settle.assert_awaited_once_with(operation, 0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", ["http.response.start", "http.response.body"])
async def test_hosted_disconnect_closes_the_gateway_even_before_first_frame(disconnect):
    from starlette.requests import ClientDisconnect

    async def chunks():
        yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
        pytest.fail("Unexpected second frame")

    upstream = httpx.Response(200, content=chunks())
    reply = proxy._HostedStream(upstream, uuid4(), Offer(**MODEL), 32)

    async def send(message):
        if message["type"] == disconnect:
            raise OSError("disconnect")

    with pytest.raises((ClientDisconnect, OSError)):
        await reply({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)
    assert upstream.is_closed
