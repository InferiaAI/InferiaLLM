"""Distributor selections constrain both discovery and paid inference."""

from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from inferia_hosted import config, ledger
from inferia_hosted.offer import ServiceOffer
from test_accounts_ledger import auth, identity

ADMIN = auth("operator")
PARTNERS = "admin/distributors"
CHAT = {"model": "lab-model", "messages": [{"role": "user", "content": "Test"}]}
VECTOR = {"model": "vectors", "input": "Test"}


@pytest.fixture
def catalog(client, gateway):
    models = gateway.state.hosted_models
    models["retail"] = models["lab-model"].model_copy(update={"id": "retail", "distributor": False})
    models["vectors"] = ServiceOffer(
        id="vectors", name="Search", task="embedding", max_characters=16, request_micros=17,
        region="lab", country_code="US", service_key_env="INFERIA_SERVING_LAB_KEY",
        public=False, distributor=True,
    )
    return models


async def listed(client, key, path="v1/models"):
    response = await client.get(path, headers=auth(key))
    assert response.status_code == 200
    return [item["id"] for item in response.json()["data"]]


@pytest.mark.asyncio
async def test_restricted_discovery_dispatch_and_rotation(client, catalog):
    selected = ["lab-model"]
    partner = (await client.post(PARTNERS, headers=ADMIN, json={**identity(), "model_ids": selected})).json()
    account, key = partner["account_id"], partner["api_key"]
    path = f"{PARTNERS}/{account}"
    assert partner["model_ids"] == selected
    assert (await client.get(f"admin/accounts/{account}", headers=ADMIN)).json()["model_ids"] == selected
    directory = await client.get("admin/directory", headers=ADMIN,
                                 params={"kind": "distributor", "q": partner["email"]})
    row, = directory.json()["accounts"]
    assert row["model_ids"] == selected and key not in directory.text

    # A new partner offer never broadens an existing explicit selection.
    catalog["new"] = catalog["lab-model"].model_copy(update={"id": "new"})
    assert await listed(client, key) == selected
    assert await listed(client, key, "v1/services") == []
    assert (await client.post("v1/embeddings", headers=auth(key), json=VECTOR)).status_code == 404
    # No credit. Only the approved model can reach the ledger.
    assert (await client.post("v1/chat/completions", headers=auth(key), json=CHAT)).status_code == 402
    catalog["lab-model"].distributor = False
    assert await listed(client, key) == []
    assert (await client.post("v1/chat/completions", headers=auth(key), json=CHAT)).status_code == 404
    catalog["lab-model"].distributor = True

    changed = await client.put(path + "/models", headers=ADMIN, json={"model_ids": ["vectors"]})
    assert changed.json() == {"account_id": account, "model_ids": ["vectors"]}
    assert await listed(client, key) == []
    assert await listed(client, key, "v1/services") == ["vectors"]
    rotated = (await client.post(path + "/keys/rotate", headers=ADMIN)).json()
    assert rotated["model_ids"] == ["vectors"]
    assert (await client.get("v1/services", headers=auth(key))).status_code == 401
    key = rotated["api_key"]
    await ledger.migrate(config.database_url())
    assert await listed(client, key, "v1/services") == ["vectors"]
    for stream in (True, False):
        denied = await client.post("v1/chat/completions", headers=auth(key), json={**CHAT, "stream": stream})
        assert denied.status_code == 404
    assert (await client.post("v1/embeddings", headers=auth(key), json=VECTOR)).status_code == 402

    reset = await client.put(path + "/models", headers=ADMIN, json={"model_ids": None})
    assert reset.json()["model_ids"] is None
    assert await listed(client, key) == ["lab-model", "new"]
    assignments = await ledger.pool().fetch(
        """SELECT operator_id, model_ids FROM inferia_hosted.distributor_access
           WHERE account_id=$1 ORDER BY event_id""", UUID(account),
    )
    assert [tuple(row) for row in assignments] == [
        ("operator-id", selected), ("operator-id", ["vectors"]), ("operator-id", None),
    ]


@pytest.mark.asyncio
async def test_invalid_selections_and_unauthorized_edits_never_grant_access(client, catalog):
    who = identity()
    invalid = [[], ["*"], ["lab-model", "unknown"], ["retail"], ["vectors", "vectors"],
               "vectors", [None], [str(i) for i in range(257)]]
    for selection in [None, *invalid]:
        result = await client.post(PARTNERS, headers=ADMIN, json={**who, "model_ids": selection})
        assert result.status_code == 422
    partner = (await client.post(PARTNERS, headers=ADMIN, json={**who, "model_ids": ["vectors"]})).json()
    path = f"{PARTNERS}/{partner['account_id']}/models"
    assert (await client.put(path, headers=ADMIN, json={})).status_code == 422
    for selection in invalid:
        assert (await client.put(path, headers=ADMIN, json={"model_ids": selection})).status_code == 422
    for headers, expected in [({}, 401), (auth("sso"), 403), (auth(partner["api_key"]), 401)]:
        result = await client.put(path, headers=headers, json={"model_ids": None})
        assert result.status_code == expected
    assert await listed(client, partner["api_key"]) == []
    customer = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    await client.post(f"admin/accounts/{partner['account_id']}/suspend", headers=ADMIN)
    for account_id in (customer["account_id"], partner["account_id"], uuid4()):
        result = await client.put(f"{PARTNERS}/{account_id}/models", headers=ADMIN, json={"model_ids": None})
        assert result.status_code == 404


@pytest.mark.asyncio
async def test_changed_permissions_during_upload_stop_reservation(client, catalog):
    partner = (await client.post(PARTNERS, headers=ADMIN, json=identity())).json()
    key = await ledger.authorize(partner["api_key"])
    path = f"{PARTNERS}/{key.account_id}"
    await ledger.grant(key.account_id, 100, uuid4().hex, "operator")
    await client.put(path + "/models", headers=ADMIN, json={"model_ids": ["lab-model"]})
    with pytest.raises(HTTPException) as denied:
        await ledger.reserve(key, uuid4(), "vectors", 17)
    assert denied.value.status_code == 404
    await client.post(path + "/keys/rotate", headers=ADMIN)
    with pytest.raises(HTTPException) as revoked:
        await ledger.reserve(key, uuid4(), "lab-model", 25)
    assert revoked.value.status_code == 401
    assert await ledger.pool().fetchval(
        "SELECT count(*) FROM inferia_hosted.requests WHERE account_id=$1", key.account_id,
    ) == 0
