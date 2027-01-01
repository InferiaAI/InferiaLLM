"""Run PostgreSQL tests only against a disposable inferia_hosted_test* database."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException

from inferia_hosted import HostedExtension, accounts, config, ledger
from api_gateway.config import settings
from api_gateway.rbac import middleware


def test_signup_defaults_to_closed(monkeypatch):
    monkeypatch.delenv("INFERIA_HOSTED_SIGNUP_MODE", raising=False)
    assert config.initial_signup_mode() == "closed"
    monkeypatch.setenv("INFERIA_HOSTED_SIGNUP_MODE", "unsupported")
    with pytest.raises(ValueError):
        config.initial_signup_mode()


@pytest.mark.parametrize("address", [
    "missing-at-sign", "help@localhost", "help@bad..domain.net", "a..b@example.com",
    "Support <help@example.org>", "help@example.org\r\nBcc:other@example.org",
    "help@example.org?bcc=secret@example.org", "help%0a@example.org",
    "help@example.org,other@example.org", "help@example.org ",
])
def test_public_contact_rejects_ambiguous_or_unsafe_addresses(monkeypatch, address):
    monkeypatch.setenv("INFERIA_HOSTED_SUPPORT_EMAIL", address)
    with pytest.raises(ValueError, match="INFERIA_HOSTED_SUPPORT_EMAIL") as error:
        config.support_email()
    assert address not in str(error.value)


def test_ignores_installed_extension_by_default(monkeypatch):
    monkeypatch.delenv("INFERIA_HOSTED_ENABLED", raising=False)
    app = FastAPI()
    HostedExtension().mount(app)
    assert not any(route.path.startswith("/hosted") for route in app.routes)
    assert not getattr(app.state, "extension_public_routes", None)


def test_only_exact_customer_paths_own_their_authentication(monkeypatch):
    monkeypatch.setenv("INFERIA_HOSTED_ENABLED", "true")
    app = FastAPI()
    HostedExtension().mount(app)
    public = app.state.extension_public_routes
    assert ("POST", "/hosted/signup") in public
    assert ("POST", "/hosted/account") not in public
    assert all("/admin" not in path for _, path in public)


@pytest.fixture
def gateway():
    return FastAPI()


@pytest_asyncio.fixture
async def client(monkeypatch, gateway):
    dsn = os.getenv("INFERIA_HOSTED_TEST_DSN")
    if not dsn:
        pytest.skip("Set INFERIA_HOSTED_TEST_DSN to an isolated PostgreSQL test database")
    assert urlparse(dsn).path.startswith("/inferia_hosted_test")
    monkeypatch.setenv("INFERIA_HOSTED_ENABLED", "true")
    monkeypatch.setenv("INFERIA_HOSTED_SIGNUP_MODE", "public")
    monkeypatch.delenv("INFERIA_HOSTED_SUPPORT_EMAIL", raising=False)
    monkeypatch.setenv("INFERIA_HOSTED_MODELS_FILE", str(Path(__file__).parents[1] / "models.example.yaml"))
    monkeypatch.setenv("INFERIA_SERVING_LAB_KEY", "test-service-key")
    monkeypatch.setattr(config, "database_url", lambda: dsn)
    monkeypatch.setattr(settings, "superadmin_email", "owner@example.com")
    monkeypatch.setattr(middleware, "_auth_cache", {
        token: SimpleNamespace(user_id="operator-id", local_session=local, email="owner@example.com")
        for token, local in [("operator", True), ("sso", False)]
    })
    monkeypatch.setattr(accounts._auth_limit, "_store", {})
    monkeypatch.setattr(accounts._email_limit, "_store", {})
    extension = HostedExtension()
    await extension.migrate(dsn)
    await extension.migrate(dsn)
    app = gateway
    app.middleware("http")(middleware.auth_middleware)
    extension.mount(app)
    root = FastAPI()
    root.mount("/api", app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=root), base_url="http://example.com/api/hosted/"
        ) as http:
            # Each test uses its own signup policy in the disposable database.
            reset = await http.put("admin/signup", json={"mode": "public"}, headers=auth("operator"))
            assert reset.status_code == 200
            yield http
    assert app.state.hosted_client.is_closed
    assert ledger._pool is None


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def identity():
    return {"email": f"{uuid4().hex}@example.com"}


@pytest.mark.asyncio
async def test_signup_login_rotation_logout_and_suspension(client):
    creds = {**identity(), "password": "consumer-test-passphrase"}
    oversized = await client.post("signup", json={**creds, "password": "x" * 4096})
    assert oversized.status_code == 413
    assert (await client.post("login", data=creds)).status_code == 415
    invalid = await client.post("login", json={"password": creds["password"]})
    assert invalid.status_code == 422 and creds["password"] not in invalid.text
    assert (await client.post("signup", json={**creds, "kind": "distributor"})).status_code == 422
    assert (await client.post("signup", json={**creds, "password": "é" * 37})).status_code == 422
    created = await client.post("signup", json=creds)
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    data = created.json()
    assert data["kind"] == "customer"
    assert data["available_micros"] == data["held_micros"] == 0
    session, key = auth(data["session_token"]), auth(data["api_key"])
    assert (await client.get("account", headers=key)).status_code == 401
    assert (await client.get("v1/models", headers=session)).status_code == 401
    assert (await client.get("v1/models", headers=key)).status_code == 200
    account_response = await client.get("account", headers=session)
    assert account_response.headers["cache-control"] == "no-store"
    assert account_response.json()["recent_requests"] == account_response.json()["credit_grants"] == []
    assert (await client.post("signup", json=creds)).status_code == 409
    assert (await client.post("login", json={**creds, "password": "wrong-test-password"})).status_code == 401
    login = await client.post("login", json=creds)
    assert login.headers["cache-control"] == "no-store"
    logged = login.json()
    assert "api_key" not in logged
    assert (await client.get("account", headers=session)).status_code == 401
    session = auth(logged["session_token"])
    rotation = await client.post("keys/rotate", headers=session)
    assert rotation.headers["cache-control"] == "no-store"
    rotated = rotation.json()
    assert (await client.get("v1/models", headers=key)).status_code == 401
    new_key = auth(rotated["api_key"])
    assert (await client.get("v1/models", headers=new_key)).status_code == 200
    assert (await client.post("logout", headers=session)).status_code == 204
    assert (await client.get("account", headers=session)).status_code == 401
    account_id = data["account_id"]
    assert (await client.post(f"admin/accounts/{account_id}/suspend", headers=auth("operator"))).status_code == 200
    assert (await client.get("v1/models", headers=new_key)).status_code == 401
    account = await ledger.pool().fetchrow(
        "SELECT * FROM inferia_hosted.accounts WHERE account_id=$1", UUID(account_id),
    )
    assert account["key_digest"] == ledger.digest(rotated["api_key"])
    assert account["password_hash"] != creds["password"].encode()


@pytest.mark.asyncio
async def test_customer_history_is_bounded_private_and_distinguishes_holds(client):
    async def signup():
        response = await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})
        return response.json()

    customer, other = await signup(), await signup()
    account_id = UUID(customer["account_id"])
    requests = [uuid4() for _ in range(12)]
    for amount, request_id in enumerate(requests, 1):
        await ledger.grant(account_id, amount, f"internal-{uuid4()}", "private-operator")
        await ledger.reserve(account_id, request_id, "lab-model", 1)
        if request_id != requests[-1]:
            await ledger.settle(request_id, 1, 3, 5, operator_id="private-operator", reason="private-note")
    other_id = UUID(other["account_id"])
    await ledger.grant(other_id, 9999, f"internal-{uuid4()}", "private-operator")
    await ledger.reserve(other_id, uuid4(), "private-model", 2)

    response = await client.get("account", headers=auth(customer["session_token"]))
    assert response.status_code == 200
    for secret in ("private-", "internal-", "operator_id", "reference", "settled_by",
                   "settlement_reason", "digest", "password", customer["session_token"], customer["api_key"]):
        assert secret not in response.text
    summary = response.json()
    grants = summary["credit_grants"]
    assert all(set(row) == {"created_at", "amount_micros"} for row in grants)
    assert [row["amount_micros"] for row in grants] == list(range(12, 2, -1))
    recent = summary["recent_requests"]
    assert [row["request_id"] for row in recent] == [str(rid) for rid in requests[-1:1:-1]]
    pending, settled = recent[:2]
    assert pending["reserved_micros"] == summary["held_micros"] == 1
    assert pending["charge_micros"] is pending["settled_at"] is None
    assert pending["input_tokens"] is pending["output_tokens"] is None
    assert settled["settled_at"] and settled["created_at"]
    assert settled["charge_micros"] == 1
    assert (settled["input_tokens"], settled["output_tokens"]) == (3, 5)


@pytest.mark.asyncio
async def test_distributor_admin_boundary_and_idempotent_topups(client):
    who = identity()
    assert (await client.post("admin/distributors", json=who)).status_code == 401
    assert (await client.post("admin/distributors", json=who, headers=auth("sso"))).status_code == 403
    admin = auth("operator")
    data = (await client.post("admin/distributors", json=who, headers=admin)).json()
    account_id = data["account_id"]
    assert data["kind"] == "distributor"
    assert "session_token" not in data
    assert await ledger.authorize(data["api_key"]) == (UUID(account_id), "distributor")
    rotated = await client.post(f"admin/distributors/{account_id}/keys/rotate", headers=admin)
    assert rotated.status_code == 200
    assert (await client.get("v1/models", headers=auth(data["api_key"]))).status_code == 401
    payload = {"account_id": account_id, "reference": uuid4().hex, "amount_micros": 25_000_000}
    assert (await client.post("admin/credits", json=payload)).status_code == 401
    assert (await client.post("admin/credits", json=payload, headers=auth("sso"))).status_code == 403
    requests = [client.post("admin/credits", json=payload, headers=admin) for _ in range(12)]
    grants = await asyncio.gather(*requests)
    assert sum(response.json()["credited"] for response in grants) == 1
    assert (await client.post("admin/credits", json={**payload, "amount_micros": 1}, headers=admin)).status_code == 409
    account = (await client.get(f"admin/accounts/{account_id}", headers=admin)).json()
    assert account["balance_micros"] == 25_000_000


@pytest.mark.asyncio
async def test_racing_spends_and_retry_settlement_preserve_balance(client):
    admin = auth("operator")
    creds = {**identity(), "password": "consumer-test-passphrase"}
    customer = (await client.post("signup", json=creds)).json()
    account = UUID(customer["account_id"])
    await ledger.grant(account, 100, uuid4().hex, "operator")
    operations = [uuid4() for _ in range(20)]
    results = await asyncio.gather(
        *(ledger.reserve(account, op, "lab-model", 30) for op in operations),
        return_exceptions=True,
    )
    admitted = [op for op, result in zip(operations, results) if result is None]
    assert len(admitted) == 3
    assert all(isinstance(exc, HTTPException) and exc.status_code == 402 for exc in results if exc)
    first, second, third = admitted
    with pytest.raises(HTTPException) as duplicate:
        await ledger.reserve(account, first, "lab-model", 1)
    assert duplicate.value.status_code == 409
    with pytest.raises(HTTPException) as over:
        await ledger.settle(first, 31, 10, 2)
    assert over.value.status_code == 409
    await asyncio.gather(*(ledger.settle(first, 22, 10, 2) for _ in range(5)))
    with pytest.raises(HTTPException) as changed:
        await ledger.settle(first, 21, 10, 2)
    assert changed.value.status_code == 409
    await ledger.settle(second, 0, 0, 0)
    session = auth(customer["session_token"])
    summary = (await client.get("account", headers=session)).json()
    assert summary["available_micros"] == 48
    assert len(summary["recent_requests"]) == 3
    assert summary["total_spent_micros"] == 22
    pending = (await client.get("admin/pending", headers=admin)).json()
    assert any(item["request_id"] == str(third) for item in pending)
    resolution = {
        "request_id": str(third), "charge_micros": 8, "input_tokens": 2,
        "output_tokens": 3, "reason": "Recovered usage from engine",
    }
    assert (await client.post("admin/settle", json=resolution, headers=admin)).status_code == 204
    summary = (await client.get("account", headers=session)).json()
    assert summary["held_micros"] == 0
    assert summary["balance_micros"] == summary["available_micros"] == 70
    assert summary["total_requests"] == 3
    assert await ledger.pool().fetchval(
        "SELECT settled_by FROM inferia_hosted.requests WHERE request_id=$1", third,
    ) == "operator-id"


@pytest.mark.asyncio
async def test_portal_and_model_channel_isolation(client, gateway, monkeypatch):
    portal = await client.get("")
    assert portal.status_code == 200
    assert "frame-ancestors 'none'" in portal.headers["Content-Security-Policy"]
    assert "no-store" in portal.headers["Cache-Control"]
    for asset in ("app.js", "style.css", "logo.svg"):
        assert (await client.get(asset)).status_code == 200
    assert (await client.get("v1/models")).status_code == 401
    offer = gateway.state.hosted_models["lab-model"]
    gateway.state.hosted_models = {
        "private": offer.model_copy(update={"id": "private", "public": False}),
        "retail": offer.model_copy(update={"id": "retail", "distributor": False}),
    }
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    partner = (await client.post("admin/distributors", json=identity(), headers=auth("operator"))).json()
    catalog = await client.get("catalog")
    assert catalog.headers["cache-control"] == "no-store"
    assert catalog.json()["support_email"] is None
    assert "owner@example.com" not in catalog.text and "test-service-key" not in catalog.text
    assert catalog.json()["data"] == [{
        "id": "retail", "name": "Lab echo", "region": "lab",
        "max_input_tokens": 4096, "max_output_tokens": 128, "shared_context": False,
        "input_micros_per_million": 500000, "output_micros_per_million": 1500000,
        "input_usd_per_million": 0.5, "output_usd_per_million": 1.5,
    }]
    monkeypatch.setenv("INFERIA_HOSTED_SUPPORT_EMAIL", "help+credit@Example.com")
    gateway.state.hosted_support_email = config.support_email()
    assert (await client.get("catalog")).json()["support_email"] == "help+credit@example.com"
    for user, allowed, denied in ((customer, "retail", "private"), (partner, "private", "retail")):
        headers = auth(user["api_key"])
        response = await client.get("v1/models", headers=headers)
        assert response.headers["cache-control"] == "no-store"
        models = response.json()["data"]
        assert [m["id"] for m in models] == [allowed]
        assert "test-service-key" not in str(models)
        payload = {"model": denied, "messages": [{"role": "user", "content": "hello"}]}
        assert (await client.post("v1/chat/completions", headers=headers, json=payload)).status_code == 404
    assert (await client.post("admin/credits", headers=auth(partner["api_key"]), json={})).status_code == 401


@pytest.mark.asyncio
async def test_shared_context_bills_long_prompts_and_rejects_impossible_usage(client, gateway, monkeypatch):
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    await ledger.grant(UUID(customer["account_id"]), 10_000, uuid4().hex, "operator")
    gateway.state.hosted_models["lab-model"].shared_context = True
    usage = {"prompt_tokens": 4032, "completion_tokens": 64}

    async def engine(request):
        return httpx.Response(200, json={"usage": usage, "choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(engine)) as upstream:
        monkeypatch.setattr(gateway.state, "hosted_client", upstream)
        headers = auth(customer["api_key"])
        payload = {"model": "lab-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 64}
        response = await client.post("v1/chat/completions", headers=headers, json=payload)
        assert response.status_code == 200 and response.headers["X-Hosted-Charge-Micros"] == "2112"
        usage["prompt_tokens"] += 1
        assert (await client.post("v1/chat/completions", headers=headers, json=payload)).status_code == 502
        account = (await client.get("account", headers=auth(customer["session_token"]))).json()
        assert account["total_spent_micros"] == 2112
        assert account["held_micros"] == 2144


@pytest.mark.asyncio
async def test_prepaid_chat_failure_and_stream_accounting(client, gateway, monkeypatch):
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    session = auth(customer["session_token"])
    account_id = UUID(customer["account_id"])
    usage = {"prompt_tokens": 1200, "completion_tokens": 100}
    calls = []

    async def engine(request):
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer test-service-key"
        body = json.loads(request.content)
        assert body["model"] == "lab-model"
        assert body["max_tokens"] == 128
        # The reservation must already exist before the service gets a request.
        reserved = await ledger.pool().fetchval(
            "SELECT reserved_micros FROM inferia_hosted.requests WHERE request_id=$1",
            UUID(request.headers["X-Request-ID"]),
        )
        assert reserved == 2240
        mode = body["messages"][0]["content"]
        if mode == "offline":
            raise httpx.ConnectError("test")
        if mode == "deny":
            return httpx.Response(429)
        if mode == "bad":
            return httpx.Response(200, json={"usage": {**usage, "prompt_tokens": -1}})
        if mode == "missing":
            return httpx.Response(200, json={})
        if body["stream"]:
            assert body["stream_options"]["include_usage"]
            lines = 'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            if mode == "complete":
                lines += "data: " + json.dumps({"usage": usage}) + "\n\ndata: [DONE]\n\n"
            return httpx.Response(200, text=lines)
        return httpx.Response(200, json={"model": "internal", "usage": usage, "choices": []})

    async def chat(mode, stream=False):
        return await client.post(
            "v1/chat/completions",
            headers={**auth(customer["api_key"]), "Idempotency-Key": mode},
            json={
                "model": "lab-model", "stream": stream, "stream_options": {"include_usage": False},
                "messages": [{"role": "user", "content": mode}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(engine)) as upstream:
        monkeypatch.setattr(gateway.state, "hosted_client", upstream)
        assert (await chat("regular")).status_code == 402
        assert not calls
        await ledger.grant(account_id, 20_000, uuid4().hex, "operator")
        result = await chat("regular")
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.headers["X-Hosted-Request-ID"] == calls[-1].headers["X-Request-ID"]
        assert result.headers["X-Hosted-Charge-Micros"] == "750"
        assert result.json()["model"] == "lab-model"
        assert (await chat("regular")).status_code == 409
        assert len(calls) == 1
        stream = await chat("complete", stream=True)
        assert stream.text.endswith("data: [DONE]\n\n")
        assert stream.headers["X-Hosted-Request-ID"] == calls[-1].headers["X-Request-ID"]
        assert (await chat("deny")).status_code == 429
        assert (await chat("offline")).status_code == 503
        summary = (await client.get("account", headers=session)).json()
        assert summary["held_micros"] == 0
        assert summary["total_spent_micros"] == 1500
        assert summary["available_micros"] == 18_500
        for error in ("bad", "missing"):
            assert (await chat(error)).status_code == 502
            assert (await chat(error)).status_code == 409
        interrupted = await chat("interrupted", stream=True)
        assert "error" in interrupted.text and "[DONE]" not in interrupted.text
        summary = (await client.get("account", headers=session)).json()
        assert summary["held_micros"] == 3 * 2240
        assert summary["available_micros"] == 18_500 - 3 * 2240
        assert len(calls) == 7


@pytest.mark.asyncio
async def test_private_signup_policy_and_admin_boundary(client):
    admin = auth("operator")
    label = identity()["email"]
    for method, path, payload in (
        ("GET", "admin/signup", None),
        ("PUT", "admin/signup", {"mode": "public"}),
        ("POST", "admin/invitations", {"emails": [label]}),
    ):
        assert (await client.request(method, path, json=payload)).status_code == 401
        denied = await client.request(method, path, json=payload, headers=auth("sso"))
        assert denied.status_code == 403
    for emails in ([], [label] * 251, [label, "invalid"]):
        assert (await client.post("admin/invitations", headers=admin, json={"emails": emails})).status_code == 422
    assert (await client.put("admin/signup", headers=admin, json={"mode": "other"})).status_code == 422
    assert (await client.post("admin/invitations", headers=admin, json={"emails": [label]})).status_code == 409
    policy = await client.put("admin/signup", headers=admin, json={"mode": "closed"})
    assert policy.json() == {"mode": "closed", "pending_invitations": 0}
    # Repeated migration with an initial value of public must not reopen signup.
    await HostedExtension().migrate(config.database_url())
    assert (await client.get("catalog")).json()["signup_mode"] == "closed"
    user = {"email": label, "password": "customer-example-password"}
    assert (await client.post("signup", json=user)).status_code == 403
    partner = identity()
    assert (await client.post("admin/distributors", headers=admin, json=partner)).status_code == 201
    result = await client.post(
        "admin/invitations", headers=admin, json={"emails": [label.upper(), label, partner["email"]]}
    )
    assert result.status_code == 201 and result.headers["cache-control"] == "no-store"
    assert result.json()["skipped"] == [partner["email"]]
    (invite,) = result.json()["invitations"]
    assert invite["email"] == label and len(invite["token"]) >= 43
    assert await ledger.pool().fetchval(
        """SELECT token_digest=$1 AND created_by='operator-id'
           AND expires_at-created_at=interval '7 days'
           FROM inferia_hosted.invitations WHERE email=$2""",
        ledger.digest(invite["token"]), label,
    )
    assert (await client.get("admin/signup", headers=admin)).json() == {
        "mode": "closed", "pending_invitations": 1,
    }
    user["invitation_token"] = invite["token"]
    assert (await client.post("signup", json=user)).status_code == 403
    # Opening public signup invalidates any invitations from the private period.
    public = await client.put("admin/signup", headers=admin, json={"mode": "public"})
    assert public.json()["pending_invitations"] == 0
    await client.put("admin/signup", headers=admin, json={"mode": "invite"})
    assert (await client.post("signup", json=user)).status_code == 403


@pytest.mark.asyncio
async def test_invite_requires_matching_code_expiry_and_atomic_one_time_redemption(client):
    admin = auth("operator")
    await client.put("admin/signup", headers=admin, json={"mode": "invite"})
    email = identity()["email"]
    creds = {"email": email.upper(), "password": "customer-test-password"}

    async def issue():
        response = await client.post("admin/invitations", headers=admin, json={"emails": [email]})
        return response.json()["invitations"][0]["token"]

    first = await issue()
    code = await issue()
    assert first != code
    catalog = await client.get("catalog")
    assert catalog.json()["signup_mode"] == "invite"
    assert code not in catalog.text and email not in catalog.text
    body = {**creds, "invitation_token": code}
    for invalid in (creds, {**body, **identity()}, {**body, "invitation_token": first}):
        rejected = await client.post("signup", json=invalid)
        assert rejected.status_code == 403 and code not in rejected.text
    await ledger.pool().execute(
        "UPDATE inferia_hosted.invitations SET expires_at=now() WHERE email=$1", email,
    )
    assert (await client.post("signup", json=body)).status_code == 403
    assert (await client.get("admin/signup", headers=admin)).json()["pending_invitations"] == 0
    body["invitation_token"] = await issue()
    replies = await asyncio.gather(*(client.post("signup", json=body) for _ in range(3)))
    assert sorted(response.status_code for response in replies) == [201, 403, 403]
    assert all(body["invitation_token"] not in reply.text for reply in replies)
    assert (await client.post("signup", json=body)).status_code == 403
    assert not await ledger.pool().fetchval("SELECT true FROM inferia_hosted.invitations WHERE email=$1", email)
    await client.put("admin/signup", headers=admin, json={"mode": "closed"})
    assert (await client.post("login", json=creds)).status_code == 200


@pytest.mark.asyncio
async def test_signup_rechecks_policy_after_hash_and_rolls_back_on_error(client, monkeypatch):
    admin = auth("operator")
    creds = {**identity(), "password": "customer-test-password"}
    original = accounts._check_signup
    async def closing(*args, **kwargs):
        await original(*args, **kwargs)
        if not kwargs["redeem"]:
            await client.put("admin/signup", headers=admin, json={"mode": "invite"})
    with monkeypatch.context() as patch:
        patch.setattr(accounts, "_check_signup", closing)
        assert (await client.post("signup", json=creds)).status_code == 403

    response = await client.post("admin/invitations", headers=admin, json={"emails": [creds["email"]]})
    creds["invitation_token"] = response.json()["invitations"][0]["token"]

    async def failing(*args):
        raise HTTPException(409, "Insert failed")

    with monkeypatch.context() as patch:
        patch.setattr(accounts, "_create", failing)
        assert (await client.post("signup", json=creds)).status_code == 409
    assert (await client.post("signup", json=creds)).status_code == 201


@pytest.mark.parametrize("value", [
    "http://example.org", "https://name@example.org", "https://example.org/path",
    "https://example.org?secret", "javascript:alert(1)", "https://example.org:0",
])
def test_private_handoff_rejects_ambiguous_origins(monkeypatch, value):
    from inferia_hosted.reporting import public_origin

    monkeypatch.setenv("INFERIA_HOSTED_PUBLIC_ORIGIN", value)
    with pytest.raises(ValueError):
        public_origin()


@pytest.mark.asyncio
async def test_reports_and_statement_count_once_and_never_expose_secrets(client):
    import csv
    from datetime import datetime, timezone

    admin = auth("operator")
    partner = (await client.post("admin/distributors", json=identity(), headers=admin)).json()
    account = UUID(partner["account_id"])
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    statement = f"admin/distributors/{account}/statement?month={month}"
    directory = "admin/directory?kind=distributor"
    for route in ["admin/report", directory, statement]:
        assert (await client.get(route)).status_code == 401
        assert (await client.get(route, headers=auth("sso"))).status_code == 403
        assert (await client.get(route, headers=auth(partner["api_key"]))).status_code == 401
    assert (await client.get("admin/report?days=31", headers=admin)).status_code == 422

    async def summary():
        response = await client.get("admin/report?days=7", headers=admin)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert set(response.json()["models"][0]) == {"id", "public", "distributor"}
        return {row["kind"]: row for row in response.json()["channels"]}

    before = await summary()
    await ledger.grant(account, 1000, str(uuid4()), "operator")
    first, second, third = uuid4(), uuid4(), uuid4()
    for rid in [first, second, third]:
        await ledger.reserve(account, rid, "lab-model", 200)
    with pytest.raises(HTTPException):
        await ledger.reserve(account, uuid4(), "lab-model", 800)
    await asyncio.gather(*(ledger.settle(first, 15, 10, 5) for _ in range(4)))
    await ledger.settle(second, 0, 0, 0)
    after = await summary()
    assert before["customer"] == after["customer"]
    for key, expected in dict(requests=3, pending=1, settled=1, refunded=1, amount_micros=15,
                              prompt_tokens=10, completion_tokens=5).items():
        assert int(after["distributor"][key]) - int(before["distributor"][key]) == expected
    response = await client.get(statement, headers=admin)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    row, = csv.DictReader(response.text.splitlines())
    assert (row["model"], row["pending"], row["charge_usd_micros"]) == ("lab-model", "1", "15")
    result = await client.get(directory, params={"kind": "distributor", "q": partner["email"]}, headers=admin)
    record, = result.json()["accounts"]
    assert record["available_micros"] == "785" and record["total_spent_micros"] == "15"
    assert partner["api_key"] not in result.text and "digest" not in result.text
    await ledger.settle(third, 20, 10, 10)
    await ledger.migrate(config.database_url())
    assert int((await summary())["distributor"]["amount_micros"]) == int(before["distributor"]["amount_micros"]) + 35


@pytest.mark.asyncio
async def test_fixed_price_service_admission_scope_and_refunds(client, gateway, monkeypatch):
    from inferia_hosted.offer import ServiceOffer

    offer = ServiceOffer(
        id="vectors", name="Vector service", task="embedding", max_characters=16, request_micros=17,
        region="lab", country_code="US", service_key_env="INFERIA_SERVING_LAB_KEY",
        public=True, distributor=False,
    )
    gateway.state.hosted_models[offer.id] = offer
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    account_id = UUID(customer["account_id"])
    headers = auth(customer["api_key"])
    partner = (await client.post("admin/distributors", json=identity(), headers=auth("operator"))).json()
    private = auth(partner["api_key"])
    path = "v1/embeddings"
    payload = {"model": "vectors", "input": "example"}
    assert (await client.get("v1/services")).status_code == 401
    assert (await client.get("v1/services", headers=private)).json()["data"] == []
    assert (await client.post(path, json=payload, headers=private)).status_code == 404
    catalog = await client.get("catalog")
    assert "service_key_env" not in catalog.text and "test-service-key" not in catalog.text
    assert catalog.json()["services"][0]["request_micros"] == 17
    assert (await client.get("v1/services", headers=headers)).json()["data"] == catalog.json()["services"]
    assert len((await client.get("v1/models", headers=headers)).json()["data"]) == 1
    assert (await client.post(path, json=payload, headers=headers)).status_code == 402
    await ledger.grant(account_id, 100, uuid4().hex, "operator")
    calls = []

    async def upstream(request):
        assert request.url.path == "/inf/v1/embeddings" and request.url.host == "127.0.0.1"
        assert request.headers["authorization"] == "Bearer test-service-key"
        assert await ledger.pool().fetchval(
            "SELECT held_micros FROM inferia_hosted.accounts WHERE account_id=$1", account_id
        ) == 17
        calls.append(request)
        mode = json.loads(request.content)["input"]
        if mode == "timeout":
            raise httpx.ReadTimeout("private host details")
        if mode == "busy":
            return httpx.Response(429, text="private upstream details")
        if mode == "invalid":
            return httpx.Response(200, json={"data": [{"embedding": [True]}]})
        return httpx.Response(200, json={"data": [{"embedding": [0.1, -0.2]}], "secret": "private"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        for invalid in ({"input": "a" * 17}, {"input": ["one", "two"]}, {"url": "https://example.org"}):
            assert (await client.post(path, json={**payload, **invalid}, headers=headers)).status_code == 400
        assert (await client.post("v1/audio/speech", json=payload, headers=headers)).status_code == 404
        assert not calls
        first = {**headers, "Idempotency-Key": "once"}
        response = await client.post(path, json=payload, headers=first)
        assert response.status_code == 200
        assert response.headers["X-Hosted-Charge-Micros"] == "17"
        assert response.headers["Cache-Control"] == "no-store" and "private" not in response.text
        assert (await client.post(path, json=payload, headers=first)).status_code == 409
        for mode, status in (("timeout", 504), ("busy", 429), ("invalid", 502)):
            failure = await client.post(path, json={**payload, "input": mode}, headers=headers)
            assert failure.status_code == status and "private" not in failure.text
        assert len(calls) == 4
        state = (await client.get("account", headers=auth(customer["session_token"]))).json()
        assert (state["available_micros"], state["held_micros"], state["total_spent_micros"]) == (83, 0, 17)


@pytest.mark.asyncio
async def test_document_services_charge_only_complete_unique_results(client, gateway, monkeypatch):
    import base64

    from inferia_hosted.offer import ServiceOffer
    from scripts.smoke.fixed_services import PNG

    scope = dict(region="lab", country_code="US", service_key_env="INFERIA_SERVING_LAB_KEY",
                 public=True, distributor=False)
    gateway.state.hosted_models.update(
        scan=ServiceOffer(id="scan", name="Scan", task="ocr", max_page_tokens=128, request_micros=19, **scope),
        rank=ServiceOffer(id="rank", name="Rank", task="rerank", max_documents=2,
                          max_characters=12, request_micros=23, **scope),
    )
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    account = UUID(customer["account_id"])
    headers = auth(customer["api_key"])
    partner = (await client.post("admin/distributors", json=identity(), headers=auth("operator"))).json()
    await ledger.grant(account, 100, uuid4().hex, "operator")

    page = {"data": {"model": "scan"}, "files": {"file": ("page.png", base64.b64decode(PNG), "image/png")}}
    search = {"model": "rank", "query": "price", "documents": ["first", "second"]}
    calls = []

    async def engine(request):
        assert request.url.host == "127.0.0.1" and request.headers["authorization"] == "Bearer test-service-key"
        data = json.loads(request.content)
        calls.append(data["model"])
        first = calls.count(data["model"]) == 1
        if data["model"] == "scan":
            assert request.url.path == "/inf/v1/ocr"
            assert data == {"model": "scan", "image": "data:image/png;base64," + PNG, "max_tokens": 128}
            result = {"text": "Total 15", "truncated": first}
        else:
            assert request.url.path == "/inf/v1/rerank" and data == {**search, "top_n": 2}
            result = {"results": [{"index": 0, "relevance_score": -1, "document": "private"},
                                  {"index": 0 if first else 1, "relevance_score": 2}]}
        return httpx.Response(200, json={**result, "model": "internal", "trace": "private"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(engine)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        corrupt = {**page, "files": {"file": ("page.png", b"broken", "image/png")}}
        assert (await client.post("v1/ocr", **corrupt, headers=headers)).status_code == 400
        for invalid in ({"documents": ["a", "b", "c"]}, {"query": "x" * 13}, {"top_n": 3}):
            assert (await client.post("v1/rerank", json={**search, **invalid}, headers=headers)).status_code == 400
        assert not calls
        for path, options, failure, charge, expected in (
            ("v1/ocr", page, 422, 19, {"model": "scan", "text": "Total 15", "truncated": False}),
            ("v1/rerank", {"json": search}, 502, 23, {"model": "rank", "results": [
                {"index": 1, "relevance_score": 2}, {"index": 0, "relevance_score": -1}]}),
        ):
            assert (await client.post(path, **options, headers=auth(partner["api_key"]))).status_code == 404
            rejected = await client.post(path, **options, headers=headers)
            assert rejected.status_code == failure and "private" not in rejected.text
            once = {**headers, "Idempotency-Key": path}
            response = await client.post(path, **options, headers=once)
            assert response.json() == expected and response.headers["X-Hosted-Charge-Micros"] == str(charge)
            assert (await client.post(path, **options, headers=once)).status_code == 409
    assert calls == ["scan", "scan", "rank", "rank"]
    state = (await client.get("account", headers=auth(customer["session_token"]))).json()
    assert (state["available_micros"], state["held_micros"], state["total_spent_micros"]) == (58, 0, 42)
    charges = await ledger.pool().fetch(
        "SELECT charge_micros FROM inferia_hosted.requests WHERE account_id=$1 ORDER BY charge_micros", account
    )
    assert [row["charge_micros"] for row in charges] == [0, 0, 19, 23]


@pytest.mark.asyncio
async def test_video_polls_only_its_own_job_and_accepts_no_remote_urls(client, gateway, monkeypatch):
    from scripts.smoke.fixed_services import MP4
    from inferia_hosted.offer import ServiceOffer

    offer = ServiceOffer(
        id="film", name="Film", task="video", max_characters=100, size="1280x720", seconds=4,
        request_micros=4000, region="lab", country_code="US",
        service_key_env="INFERIA_SERVING_LAB_KEY", public=False, distributor=True,
    )
    gateway.state.hosted_models[offer.id] = offer
    user = (await client.post("admin/distributors", json=identity(), headers=auth("operator"))).json()
    headers = auth(user["api_key"])
    account_id = UUID(user["account_id"])
    assert (await client.get("catalog")).json()["services"] == []
    await ledger.grant(account_id, 15000, uuid4().hex, "operator")
    paths = []

    async def engine(request):
        paths.append(request.url.path)
        if request.method == "GET":
            assert request.url.params["model"] == "film"
            return httpx.Response(200, json={"status": "completed", "data": [{"b64_json": MP4}]})
        data = json.loads(request.content)
        assert data["size"] == "1280x720" and data["seconds"] == 4
        if data["prompt"] == "remote":
            return httpx.Response(200, json={"data": [{"url": "https://example.org/result"}]})
        if data["prompt"] == "truncated":
            return httpx.Response(200, json={"data": [{"b64_json": MP4[:32]}]})
        return httpx.Response(200, json={"id": data["prompt"], "status": "queued"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(engine)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        for prompt in ("../other", "remote", "truncated", "job123"):
            reply = await client.post("v1/videos/generations", headers=headers, json={"model": "film", "prompt": prompt})
            assert reply.status_code == (200 if prompt == "job123" else 502)
        assert reply.json()["data"] == [{"b64_json": MP4}]
        assert paths == ["/inf/v1/videos/generations"] * 4 + ["/inf/v1/videos/job123"]
        assert await ledger.pool().fetchval(
            "SELECT balance_micros-held_micros FROM inferia_hosted.accounts WHERE account_id=$1", account_id
        ) == 11000


@pytest.mark.parametrize("setting", ["0", "65", "-1", "1.5", ""])
def test_invalid_fixed_price_concurrency_is_rejected(monkeypatch, setting):
    monkeypatch.setenv("INFERIA_HOSTED_SERVICE_CONCURRENCY", setting)
    with pytest.raises(ValueError):
        config.service_concurrency()


@pytest.mark.asyncio
async def test_fixed_service_upload_and_pressure_limits(client, gateway, monkeypatch):
    from inferia_hosted.offer import ServiceOffer
    from inferia_hosted import media

    offer = ServiceOffer(
        id="notes", name="Notes", task="transcription", seconds=5, request_micros=800,
        region="lab", country_code="US", service_key_env="INFERIA_SERVING_LAB_KEY",
        public=True, distributor=False,
    )
    gateway.state.hosted_models[offer.id] = offer
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    headers = auth(customer["api_key"])
    path = "v1/audio/transcriptions"
    invalid = dict(headers=headers, data={"model": "notes"}, files={"file": ("a.wav", b"invalid", "audio/wav")})
    assert (await client.post(path, **invalid)).status_code == 400
    monkeypatch.setattr(media, "MAX_UPLOAD", 128)
    assert (await client.post(path, **invalid)).status_code == 413
    monkeypatch.setattr(gateway.state, "hosted_service_slots", asyncio.Semaphore(0))
    assert (await client.post(path, **invalid)).status_code == 429
    assert (await client.get("v1/models", headers=headers)).status_code == 200
    account = (await client.get("account", headers=auth(customer["session_token"]))).json()
    assert not account["recent_requests"] and not account["held_micros"]


def test_wav_bounds_and_metadata():
    import io
    import wave
    from common.media import pcm_wave

    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))
    sample = audio.getvalue()
    assert pcm_wave(sample + b"discard me", 2) == sample
    for data, seconds in [(sample, 1), (sample[:-1], 2), (sample[:12] + bytes(48), 2)]:
        with pytest.raises(ValueError):
            pcm_wave(data, seconds)
