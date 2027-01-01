"""Exercise public chat names and deployment selection without sending network traffic."""

import json
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from fastapi import FastAPI
from pydantic import ValidationError

from inferia_hosted import proxy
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
        return account, kind

    async def reserve(owner, operation, model, amount):
        assert owner == account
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
