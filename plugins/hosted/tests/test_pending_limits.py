"""The ledger limits unpaid work across serving processes and model types."""

import asyncio
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from fastapi import HTTPException

from inferia_hosted import config, ledger
from inferia_hosted.offer import ServiceOffer
from test_accounts_ledger import auth, identity

ADMIN = auth("operator")


async def set_limit(client, account_id, limit):
    response = await client.put(
        f"admin/accounts/{account_id}/limit", headers=ADMIN, json={"pending_limit": limit},
    )
    assert response.status_code == 200
    assert response.json() == {"account_id": str(account_id), "pending_limit": limit}


@pytest.mark.asyncio
async def test_limit_admin_boundary_validation_and_audit(client):
    partner = (await client.post("admin/distributors", headers=ADMIN, json=identity())).json()
    account = UUID(partner["account_id"])
    route = f"admin/accounts/{account}"
    assert (await client.get(route, headers=ADMIN)).json()["pending_limit"] is None
    for headers, expected in [({}, 401), (auth("sso"), 403), (auth(partner["api_key"]), 401)]:
        response = await client.put(route + "/limit", headers=headers, json={"pending_limit": 1})
        assert response.status_code == expected
    assert (await client.put(route + "/limit", headers=ADMIN, json={})).status_code == 422
    for invalid in (0, -1, True, 2.2, "3", 100_001):
        result = await client.put(route + "/limit", headers=ADMIN, json={"pending_limit": invalid})
        assert result.status_code == 422
    await set_limit(client, account, 100_000)
    directory = await client.get("admin/directory", headers=ADMIN,
                                 params={"kind": "distributor", "q": partner["email"]})
    row, = directory.json()["accounts"]
    assert row["pending_limit"] == 100_000
    assert (await client.get(route, headers=ADMIN)).json()["pending_limit"] == 100_000
    await set_limit(client, account, None)
    assert (await client.post(route + "/suspend", headers=ADMIN)).status_code == 200
    assert (await client.put(route + "/limit", headers=ADMIN, json={"pending_limit": 1})).status_code == 404
    rows = await ledger.pool().fetch(
        """SELECT operator_id, pending_limit FROM inferia_hosted.pending_limit_changes
           WHERE account_id=$1 ORDER BY event_id""", account,
    )
    assert [tuple(row) for row in rows] == [("operator-id", 100_000), ("operator-id", None)]


@pytest.mark.asyncio
async def test_cross_replica_limit_includes_free_work_and_admits_again_after_settlement(client):
    customer = (await client.post("signup", json={**identity(), "password": "test-passphrase"})).json()
    key = await ledger.authorize(customer["api_key"])
    await ledger.grant(key.account_id, 1_000, uuid4().hex, "operator")
    await set_limit(client, key.account_id, 3)
    ids = [uuid4() for _ in range(24)]
    async with asyncpg.create_pool(config.database_url(), min_size=1, max_size=4) as second:
        async def attempt(i):
            db = second if i % 2 else ledger.pool()
            async with db.acquire() as conn, conn.transaction():
                await ledger.reserve(key, ids[i], "lab-model", 10, connection=conn)

        results = await asyncio.gather(*(attempt(i) for i in range(len(ids))), return_exceptions=True)
    active = [rid for rid, result in zip(ids, results) if result is None]
    assert len(active) == 3
    assert all(isinstance(e, HTTPException) and e.status_code == 429 for e in results if e)
    assert await ledger.pool().fetchval(
        "SELECT count(*) FROM inferia_hosted.requests WHERE account_id=$1", key.account_id,
    ) == 3
    assert await ledger.pool().fetchval(
        "SELECT held_micros FROM inferia_hosted.accounts WHERE account_id=$1", key.account_id,
    ) == 30
    await ledger.settle(active[0], 5, 3, 2)
    free = uuid4()
    await ledger.reserve(key, free, "lab-model", 0)
    # Reducing the cap leaves existing holds intact. Releasing a single hold
    # still leaves us at the new limit, including the free request.
    await set_limit(client, key.account_id, 2)
    await ledger.settle(active[1], 0, 0, 0)
    with pytest.raises(HTTPException) as limited:
        await ledger.reserve(key, uuid4(), "lab-model", 0)
    assert limited.value.status_code == 429
    await ledger.settle(free, 0, 0, 0)
    await ledger.reserve(key, uuid4(), "lab-model", 0)
    await set_limit(client, key.account_id, None)
    await ledger.reserve(key, uuid4(), "lab-model", 0)


@pytest.mark.asyncio
async def test_chat_and_service_share_one_cap_without_blocking_other_partners(client, gateway, monkeypatch):
    gateway.state.hosted_models["vectors"] = ServiceOffer(
        id="vectors", name="Search", task="embedding", max_characters=16, request_micros=17,
        region="lab", country_code="US", service_key_env="INFERIA_SERVING_LAB_KEY",
        public=False, distributor=True,
    )
    partners = [(await client.post("admin/distributors", headers=ADMIN, json=identity())).json()
                for _ in range(2)]
    for partner in partners:
        account_id = UUID(partner["account_id"])
        # The chat hold consumes the entire balance. While it is pending,
        # report the temporary cap rather than asking the caller to add credit.
        await ledger.grant(account_id, gateway.state.hosted_models["lab-model"].charge(4096, 128),
                           uuid4().hex, "operator")
        await set_limit(client, account_id, 1)
    first, second = [auth(p["api_key"]) for p in partners]
    vector = {"model": "vectors", "input": "Test"}
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"embedding": [0.1]}]})
        started.set()
        await release.wait()
        return httpx.Response(200, json={"usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        chat = asyncio.create_task(client.post("v1/chat/completions", headers=first, json={
            "model": "lab-model", "messages": [{"role": "user", "content": "Hello"}],
        }))
        try:
            await asyncio.wait_for(started.wait(), 3)
            blocked = await client.post("v1/embeddings", headers=first, json=vector)
            assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "2"
            assert (await client.post("v1/embeddings", headers=second, json=vector)).status_code == 200
            assert len(calls) == 2
        finally:
            release.set()
            assert (await chat).status_code == 200
        assert (await client.post("v1/embeddings", headers=first, json=vector)).status_code == 200
