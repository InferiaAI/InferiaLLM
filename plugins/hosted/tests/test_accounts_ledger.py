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
    assert (await client.get("account", headers=session)).json()["recent_requests"] == []
    assert (await client.post("signup", json=creds)).status_code == 409
    assert (await client.post("login", json={**creds, "password": "wrong-test-password"})).status_code == 401
    logged = (await client.post("login", json=creds)).json()
    assert "api_key" not in logged
    assert (await client.get("account", headers=session)).status_code == 401
    session = auth(logged["session_token"])
    rotated = (await client.post("keys/rotate", headers=session)).json()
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
async def test_distributor_admin_boundary_and_idempotent_topups(client):
    who = identity()
    assert (await client.post("admin/distributors", json=who)).status_code == 401
    assert (await client.post("admin/distributors", json=who, headers=auth("sso"))).status_code == 403
    admin = auth("operator")
    data = (await client.post("admin/distributors", json=who, headers=admin)).json()
    account_id = data["account_id"]
    assert data["kind"] == "distributor"
    assert "session_token" not in data
    assert await ledger.account_kind(UUID(account_id)) == "distributor"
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
async def test_portal_and_model_channel_isolation(client, gateway):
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
    assert [m["id"] for m in (await client.get("catalog")).json()["data"]] == ["retail"]
    for user, allowed, denied in ((customer, "retail", "private"), (partner, "private", "retail")):
        headers = auth(user["api_key"])
        models = (await client.get("v1/models", headers=headers)).json()["data"]
        assert [m["id"] for m in models] == [allowed]
        assert "test-service-key" not in str(models)
        payload = {"model": denied, "messages": [{"role": "user", "content": "hello"}]}
        assert (await client.post("v1/chat/completions", headers=headers, json=payload)).status_code == 404
    assert (await client.post("admin/credits", headers=auth(partner["api_key"]), json={})).status_code == 401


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
