"""Hosted job admission and recovery with a disposable PostgreSQL ledger."""

import asyncio
import base64
import json
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

from inferia_hosted import config, ledger, video_jobs
from inferia_hosted.offer import ServiceOffer
from scripts.smoke.fixed_services import MP4
from test_accounts_ledger import auth, identity

PATH = "v1/videos/jobs"
BODY = {"model": "clip", "prompt": "private prompt"}
HANDLE = "private.video.handle"
COMPLETE = {"status": "completed", "data": [{"b64_json": MP4}], "untrusted": "secret"}


async def _customer(client):
    account = (await client.post("signup", json={**identity(), "password": "consumer-test-passphrase"})).json()
    owner = UUID(account["account_id"])
    await ledger.grant(owner, 500, uuid4().hex, "operator")
    return owner, auth(account["api_key"])


@pytest_asyncio.fixture
async def video(client, gateway):
    gateway.state.hosted_models["clip"] = ServiceOffer(
        id="clip", name="Movie", task="video", max_characters=64, size="1280x720", seconds=4,
        request_micros=100, region="lab", country_code="US", async_jobs=True,
        service_key_env="INFERIA_SERVING_LAB_KEY", public=True, distributor=True,
    )
    owner, headers = await _customer(client)
    return owner, {**headers, "Idempotency-Key": "submit-once"}


async def _balance(owner):
    row = await ledger.pool().fetchrow(
        """SELECT balance_micros, held_micros, total_spent_micros
           FROM inferia_hosted.accounts WHERE account_id=$1""", owner,
    )
    return tuple(row)


@pytest.mark.asyncio
async def test_retry_after_restart_never_regenerates_or_charges_twice(client, gateway, video, monkeypatch):
    owner, headers = video
    other, foreign = await _customer(client)
    calls = []
    started, release = asyncio.Event(), asyncio.Event()

    async def provider(request):
        calls.append(request.method)
        assert request.headers["authorization"] == "Bearer test-service-key"
        if request.method == "POST":
            assert request.url.path == "/inf/v1/videos/generations"
            assert json.loads(request.content) == {**BODY, "size": "1280x720", "seconds": 4}
            started.set()
            await release.wait()
            return httpx.Response(202, json={"status": "queued", "id": HANDLE})
        assert request.url.path == "/inf/v1/videos/" + HANDLE
        assert request.url.params["model"] == "clip"
        return httpx.Response(200, json=COMPLETE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        first = asyncio.create_task(client.post(PATH, headers=headers, json=BODY))
        try:
            await asyncio.wait_for(started.wait(), 3)
            queued = await client.post(PATH, headers=headers, json=BODY)
            assert queued.status_code == 202 and queued.json()["status"] == "queued"
            assert await _balance(owner) == (500, 100, 0)
            assert calls == ["POST"]
        finally:
            release.set()
        accepted = await first
        operation = queued.json()["id"]
        assert accepted.status_code == 202 and accepted.json()["id"] == operation
        assert accepted.headers["Retry-After"] == "2" and HANDLE not in accepted.text
        job = await ledger.pool().fetchrow(
            "SELECT * FROM inferia_hosted.video_jobs WHERE request_id=$1", UUID(operation)
        )
        assert BODY["prompt"] not in str(job)
        conflict = await client.post(PATH, headers=headers, json={**BODY, "prompt": "changed"})
        assert conflict.status_code == 409
        assert (await client.get(PATH, params={"id": operation}, headers=foreign)).status_code == 404
        assert await _balance(other) == (500, 0, 0)
        with pytest.raises(HTTPException) as exc:
            await ledger.settle(UUID(operation), 100, 0, 0, operator_id="admin", reason="check")
        assert exc.value.status_code == 409
        # The replacement process uses the same database and updated catalog.
        await ledger.close()
        await ledger.migrate(config.database_url())
        await ledger.start(config.database_url())
        gateway.state.hosted_models["clip"].request_micros = 200
        delivered = await client.get(PATH, params={"id": operation}, headers=headers)
        assert delivered.status_code == 200
        assert delivered.headers["X-Hosted-Charge-Micros"] == "100"
        assert delivered.headers["Cache-Control"] == "no-store"
        assert delivered.json() == {**accepted.json(), "status": "completed", "data": COMPLETE["data"]}
        again = await client.post(PATH, headers=headers, json=BODY)
        assert again.json() == delivered.json()
        assert calls == ["POST", "GET", "GET"]
        assert await _balance(owner) == (400, 0, 100)


@pytest.mark.asyncio
async def test_dead_poller_recovery_changed_content_and_pruning(client, gateway, video, monkeypatch):
    owner, headers = video
    calls = []
    # A different valid MP4 with a padding box must not replace the paid result.
    changed = base64.b64encode(base64.b64decode(MP4) + b"\x00\x00\x00\x08free").decode()

    def provider(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(202, json={"status": "queued", "id": HANDLE})
        if len(calls) == 2:
            return httpx.Response(200, json=COMPLETE)
        return httpx.Response(200, json={**COMPLETE, "data": [{"b64_json": changed}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        job = (await client.post(PATH, headers=headers, json=BODY)).json()
        url = PATH + "?id=" + job["id"]
        await ledger.pool().execute(
            """UPDATE inferia_hosted.video_jobs SET lease=$2, poll_after=now()-interval '1 second'
               WHERE request_id=$1""", UUID(job["id"]), uuid4(),
        )
        assert (await client.get(url, headers=headers)).json()["data"] == COMPLETE["data"]
        assert (await client.get(url, headers=headers)).status_code == 410
        await ledger.pool().execute(
            "UPDATE inferia_hosted.video_jobs SET expires_at=now()-interval '2 days' WHERE request_id=$1",
            UUID(job["id"]),
        )
        await video_jobs.expire_jobs()
        assert (await client.get(url, headers=headers)).status_code == 404
        assert (await client.post(PATH, headers=headers, json=BODY)).status_code == 409
        assert await _balance(owner) == (400, 0, 100)
        assert calls == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_parallel_poll_and_expiry_release_only_once(client, gateway, video, monkeypatch):
    owner, headers = video
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"id": HANDLE, "status": "in_progress"})
        started.set()
        await release.wait()
        return httpx.Response(200, json=COMPLETE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        accepted = await client.post(PATH, headers=headers, json=BODY)
        job_id = accepted.json()["id"]
        url = PATH + "?id=" + job_id
        first = asyncio.create_task(client.get(url, headers=headers))
        try:
            await asyncio.wait_for(started.wait(), 3)
            assert (await client.get(url, headers=headers)).status_code == 202
            assert calls == ["POST", "GET"]
            await ledger.pool().execute(
                "UPDATE inferia_hosted.video_jobs SET expires_at=now() WHERE request_id=$1", UUID(job_id)
            )
            await asyncio.gather(video_jobs.expire_jobs(), video_jobs.expire_jobs())
        finally:
            release.set()
        assert (await first).status_code == 409
        assert (await client.get(url, headers=headers)).json()["status"] == "expired"
        assert (await client.post(PATH, headers=headers, json=BODY)).json()["status"] == "expired"
        assert await _balance(owner) == (500, 0, 0)
        assert calls == ["POST", "GET"]


@pytest.mark.parametrize("per_account,global_limit", [
    ("0", "10"), ("1025", "2048"), ("+4", "128"), ("4", "2"), ("4", "100001"), ("4", ""),
])
def test_job_limits_fail_closed(monkeypatch, per_account, global_limit):
    monkeypatch.setenv("INFERIA_HOSTED_VIDEO_ACCOUNT_LIMIT", per_account)
    monkeypatch.setenv("INFERIA_HOSTED_VIDEO_GLOBAL_LIMIT", global_limit)
    with pytest.raises(ValueError):
        config.video_limits()


@pytest.mark.asyncio
async def test_offer_opt_in_account_channel_and_body_restrictions(client, gateway, video):
    owner, headers = video
    offer = gateway.state.hosted_models["clip"]
    assert (await client.get("catalog")).json()["services"][0]["async_jobs"] is True
    assert (await client.post(PATH, json=BODY)).status_code == 401
    no_key = {"Authorization": headers["Authorization"]}
    assert (await client.post(PATH, headers=no_key, json=BODY)).status_code == 400
    assert (await client.post(PATH, headers=headers, json={**BODY, "url": "https://example.org"})).status_code == 400
    assert (await client.get(PATH, headers=headers, params={"id": HANDLE})).status_code == 400
    offer.async_jobs = False
    assert "async_jobs" not in (await client.get("catalog")).json()["services"][0]
    assert (await client.post(PATH, headers=headers, json=BODY)).status_code == 404
    offer.async_jobs = True
    offer.distributor = False
    distributor = (await client.post("admin/distributors", json=identity(), headers=auth("operator"))).json()
    partner = {**auth(distributor["api_key"]), "Idempotency-Key": "submit-once"}
    assert (await client.post(PATH, headers=partner, json=BODY)).status_code == 404
    assert await _balance(owner) == (500, 0, 0)


@pytest.mark.asyncio
async def test_video_access_follows_current_distributor_selection(client, gateway, video, monkeypatch):
    admin = auth("operator")
    account = (await client.post("admin/distributors", headers=admin,
                                 json={**identity(), "model_ids": ["clip"]})).json()
    owner = UUID(account["account_id"])
    await ledger.grant(owner, 500, uuid4().hex, "operator")
    headers = {**auth(account["api_key"]), "Idempotency-Key": "video-once"}
    path = f"admin/distributors/{owner}/models"
    calls = []

    def provider(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(202, json={"id": HANDLE, "status": "queued"})
        return httpx.Response(200, json=COMPLETE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        job = (await client.post(PATH, headers=headers, json=BODY)).json()
        url = f"{PATH}?id={job['id']}"

        # An idempotent POST may also return an existing job. Change access
        # after authentication, while the retry body is still arriving.
        async def delayed_upload():
            change = await client.put(path, headers=admin, json={"model_ids": ["lab-model"]})
            assert change.status_code == 200
            yield json.dumps(BODY).encode()

        retry = await client.post(PATH, headers={**headers, "Content-Type": "application/json"},
                                  content=delayed_upload())
        assert retry.status_code == 404
        assert (await client.get(url, headers=headers)).status_code == 404
        assert (await client.post(PATH, headers=headers, json=BODY)).status_code == 404
        assert (await client.post("v1/videos/generations", headers=headers, json=BODY)).status_code == 404
        assert calls == ["POST"] and await _balance(owner) == (500, 100, 0)
        await client.put(path, headers=admin, json={"model_ids": ["clip"]})
        assert (await client.get(url, headers=headers)).json()["status"] == "completed"
        assert calls == ["POST", "GET"] and await _balance(owner) == (400, 0, 100)


@pytest.mark.asyncio
async def test_open_video_uses_account_slot_and_remains_retrievable_at_limit(client, gateway, video, monkeypatch):
    owner, headers = video
    offer = gateway.state.hosted_models["lab-model"]
    offer.input_micros_per_million = offer.output_micros_per_million = 0
    calls = []

    def provider(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(202, json={"id": HANDLE, "status": "queued"})
        return httpx.Response(200, json=COMPLETE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        job = (await client.post(PATH, headers=headers, json=BODY)).json()
        # Enable the cap after submission to exercise existing reservations.
        result = await client.put(f"admin/accounts/{owner}/limit", headers=auth("operator"),
                                  json={"pending_limit": 1})
        assert result.status_code == 200
        retry = {**headers, "Idempotency-Key": "next-video"}
        assert (await client.post(PATH, headers=retry, json=BODY)).status_code == 429
        chat = await client.post("v1/chat/completions", headers={**headers, "Idempotency-Key": "chat"},
                                 json={"model": "lab-model", "messages": [{"role": "user", "content": "Test"}]})
        assert chat.status_code == 429 and chat.headers["Retry-After"] == "2"
        assert calls == ["POST"] and await _balance(owner) == (500, 100, 0)
        response = await client.get(PATH, headers=headers, params={"id": job["id"]})
        assert response.json()["status"] == "completed"
        assert (await client.post(PATH, headers=retry, json=BODY)).status_code == 202
        assert calls == ["POST", "GET", "POST"] and await _balance(owner) == (400, 100, 100)
        await ledger.pool().execute(
            "UPDATE inferia_hosted.video_jobs SET expires_at=now() WHERE account_id=$1", owner,
        )
        await video_jobs.expire_jobs()
        assert await _balance(owner) == (400, 0, 100)


@pytest.mark.asyncio
async def test_cross_account_admission_caps_and_abandoned_job_cleanup(client, gateway, video, monkeypatch):
    owner, headers = video
    other, foreign = await _customer(client)
    third, blocked = await _customer(client)
    gateway.state.hosted_video_limits = (1, 2)
    calls = []

    def provider(request):
        calls.append(request)
        return httpx.Response(202, json={"id": HANDLE, "status": "queued"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        responses = await asyncio.gather(*(
            client.post(PATH, headers={**headers, "Idempotency-Key": str(i)}, json=BODY) for i in range(4)
        ))
        assert sorted(r.status_code for r in responses) == [202, 429, 429, 429]
        second = await client.post(PATH, headers={**foreign, "Idempotency-Key": "second"}, json=BODY)
        assert second.status_code == 202
        full = await client.post(PATH, headers={**blocked, "Idempotency-Key": "third"}, json=BODY)
        assert full.status_code == 429 and len(calls) == 2
        assert await _balance(third) == (500, 0, 0)
        # Neither owner polls. The second replica must clean up even if the offer was removed.
        del gateway.state.hosted_models["clip"]
        await ledger.pool().execute(
            "UPDATE inferia_hosted.video_jobs SET expires_at=now() WHERE account_id=ANY($1::uuid[])",
            [owner, other],
        )
        monkeypatch.setattr(video_jobs, "EXPIRY_BATCH", 1)
        assert await video_jobs.expire_jobs()
        assert await video_jobs.expire_jobs()
        assert not await video_jobs.expire_jobs()
        for account in (owner, other):
            assert await _balance(account) == (500, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,code", [("timeout", 504), ("missing", 502), ("path", 502), ("cancelled", 502)])
async def test_uncertain_or_invalid_submission_is_never_retried(client, gateway, video, monkeypatch, failure, code):
    owner, headers = video
    calls = []

    def provider(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private error")
        if failure == "missing":
            return httpx.Response(200, json=COMPLETE)
        if failure == "path":
            return httpx.Response(202, json={"status": "queued", "id": "../private"})
        return httpx.Response(200, json={"status": "cancelled"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        response = await client.post(PATH, headers=headers, json=BODY)
        assert response.status_code == code and "private" not in response.text
        retry = await client.post(PATH, headers=headers, json=BODY)
        assert retry.json()["status"] == "failed" and len(calls) == 1
        assert await _balance(owner) == (500, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    {"status": "cancelled"}, {"status": "failed"}, {"status": "completed", "data": [{"url": "https://example.org"}]},
])
async def test_transient_poll_failure_keeps_hold_until_terminal_failure(client, gateway, video, monkeypatch, reply):
    owner, headers = video
    calls = []

    def provider(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(202, json={"status": "queued", "id": HANDLE})
        if len(calls) == 2:
            raise httpx.ReadTimeout("private error")
        return httpx.Response(200, json=reply)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        job = (await client.post(PATH, headers=headers, json=BODY)).json()
        url = PATH + "?id=" + job["id"]
        assert (await client.get(url, headers=headers)).status_code == 202
        assert (await client.get(url, headers=headers)).status_code == 202
        assert len(calls) == 2
        assert await _balance(owner) == (500, 100, 0)
        await ledger.pool().execute(
            "UPDATE inferia_hosted.video_jobs SET poll_after=now() WHERE request_id=$1", UUID(job["id"])
        )
        assert (await client.get(url, headers=headers)).json()["status"] == "failed"
        assert await _balance(owner) == (500, 0, 0)
        assert len(calls) == 3


@pytest.mark.asyncio
async def test_submitting_task_cancellation_refunds_immediately(client, gateway, video, monkeypatch):
    owner, headers = video
    started = asyncio.Event()

    async def provider(request):
        started.set()
        await asyncio.sleep(10)

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as fake:
        monkeypatch.setattr(gateway.state, "hosted_client", fake)
        task = asyncio.create_task(client.post(PATH, headers=headers, json=BODY))
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await _balance(owner) == (500, 0, 0)
        assert (await client.post(PATH, headers=headers, json=BODY)).json()["status"] == "failed"
