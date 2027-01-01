"""Prepaid video jobs. Only the winning insert may dispatch generation."""

import asyncio
import hashlib
import logging
from datetime import timezone
from uuid import UUID, uuid4

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from . import ledger, media
from .accounts import no_store
from .proxy import access, operation_id

router = APIRouter(prefix="/hosted", dependencies=[Depends(no_store)])
log = logging.getLogger(__name__)
PATH = "/v1/videos/jobs"
EXPIRY_BATCH = 128
RETRY = {"Retry-After": "2"}


async def _lock(conn, job_id, account, channel):
    # Always acquire job -> request -> account. No lock spans an upstream call.
    return await conn.fetchrow(
        """SELECT j.*, r.model, r.reserved_micros, j.expires_at <= clock_timestamp() AS expired,
                  j.poll_after > clock_timestamp() AS busy
           FROM inferia_hosted.video_jobs j JOIN inferia_hosted.requests r USING (request_id, account_id)
           WHERE j.request_id=$1 AND j.account_id=$2 AND j.channel=$3 FOR UPDATE OF j""",
        job_id, account, channel,
    )


async def _reserve(job_id, key, offer, prompt, limits):
    account, channel = key.account_id, key.kind
    # Remember enough to detect changed terms, never the prompt itself.
    fingerprint = hashlib.sha256(job_id.bytes + prompt.encode()).digest()
    async with ledger.pool().acquire() as conn, conn.transaction():
        # Serialize only admission. This quota spans workers and gateway replicas.
        await conn.execute("SELECT pg_advisory_xact_lock(88559239)")
        existing = await _lock(conn, job_id, account, channel)
        if existing:
            # A retry can retrieve the result without making a new reservation.
            await ledger.require_access(conn, key, offer.id)
            if existing["model"] != offer.id or existing["fingerprint"] != fingerprint:
                raise HTTPException(409, "Idempotency key belongs to another request")
            return False
        counts = await conn.fetchrow(
            """SELECT count(*) AS total, count(*) FILTER (WHERE account_id=$1) AS owned
               FROM inferia_hosted.video_jobs WHERE status IN ('queued','processing')""", account,
        )
        account_limit, total_limit = limits
        if counts["owned"] >= account_limit or counts["total"] >= total_limit:
            raise HTTPException(429, "Too many active videos", headers=RETRY)
        await ledger.reserve(key, job_id, offer.id, offer.request_micros, connection=conn)
        await conn.execute(
            """INSERT INTO inferia_hosted.video_jobs
               (request_id, account_id, channel, fingerprint, size, seconds)
               VALUES ($1,$2,$3,$4,$5,$6)""",
            job_id, account, channel, fingerprint, offer.size, offer.seconds,
        )
        return True


async def _finish(conn, job, status, digest=None):
    charge = job["reserved_micros"] if status == "completed" else 0
    await ledger.settle(job["request_id"], charge, 0, 0, connection=conn)
    await conn.execute(
        """UPDATE inferia_hosted.video_jobs SET status=$2, result_digest=$3, lease=NULL,
           handle=CASE WHEN $2='completed' THEN handle END, poll_after='-infinity'
           WHERE request_id=$1""",
        job["request_id"], status, digest,
    )


async def expire_jobs():
    """Refund abandoned holds, including submissions interrupted by a process crash."""
    for _ in range(EXPIRY_BATCH):
        async with ledger.pool().acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """SELECT request_id FROM inferia_hosted.video_jobs
                   WHERE status IN ('queued','processing') AND expires_at <= now()
                   ORDER BY expires_at LIMIT 1 FOR UPDATE SKIP LOCKED"""
            )
            if not row:
                break
            await _finish(conn, row, "expired")
    else:
        return True
    # The permanent request ID in the ledger prevents re-submission after pruning.
    await ledger.pool().execute(
        """DELETE FROM inferia_hosted.video_jobs WHERE request_id IN (
               SELECT request_id FROM inferia_hosted.video_jobs
               WHERE status IN ('completed','expired','failed') AND expires_at < now() - interval '1 day'
               ORDER BY expires_at LIMIT 1024 FOR UPDATE SKIP LOCKED
           )"""
    )
    return False


async def cleanup():
    while True:
        try:
            backlog = await expire_jobs()
        except Exception as exc:
            log.warning("Video expiry failed (%s)", type(exc).__name__)
            backlog = False
        await asyncio.sleep(1 if backlog else 60)


def _info(job, status):
    return {"id": str(job["request_id"]), "model": job["model"], "status": status,
            "expires_at": job["expires_at"].astimezone(timezone.utc).isoformat()}


def _response(job, status):
    pending = status in ("queued", "processing")
    headers = {"Cache-Control": "no-store", "X-Hosted-Request-ID": str(job["request_id"])}
    if pending:
        headers.update(RETRY)
    return JSONResponse(_info(job, status), status_code=202 if pending else 200, headers=headers)


async def _submit(client, job_id, account, channel, offer, options):
    handle = None
    try:
        base, headers = media._gateway(offer, job_id)
        with anyio.fail_after(120):
            result = await media._read(client, "POST", base + "/v1/videos/generations",
                                       offer, headers, **options)
        candidate = result.get("id")
        if (result.get("status") not in media.PENDING or not isinstance(candidate, str)
                or not media.JOB_HANDLE.fullmatch(candidate)):
            raise HTTPException(502, "Video service did not accept the job")
        handle = candidate
    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, "Video submission timed out") from None
    except (ValueError, RecursionError, httpx.HTTPError):
        raise HTTPException(502, "Video submission failed") from None
    finally:
        # An ambiguous submission is never dispatched again. Cancellation either
        # saves the returned handle or refunds the hold. Expiry covers a crash.
        with anyio.CancelScope(shield=True):
            async with ledger.pool().acquire() as conn, conn.transaction():
                job = await _lock(conn, job_id, account, channel)
                if job and job["status"] == "queued":
                    if handle is None or job["expired"]:
                        await _finish(conn, job, "expired" if job["expired"] else "failed")
                    else:
                        await conn.execute(
                            """UPDATE inferia_hosted.video_jobs SET status='processing', handle=$2
                               WHERE request_id=$1""", job_id, handle,
                        )
    return _response(job, "expired" if job["expired"] else "processing")


def _video(job, offer, result):
    encoded, raw = media._validated_file(offer, media._single_result(result))
    response = JSONResponse({**_info(job, "completed"), "data": [{"b64_json": encoded}]})
    return response, hashlib.sha256(raw).digest()


async def _fetch(client, job, offer):
    # A service key and private handle come exclusively from trusted state.
    # Preserve the size and duration bought even if the catalog has changed.
    offer = offer.model_copy(update={"size": job["size"], "seconds": job["seconds"]})
    base, headers = media._gateway(offer, job["request_id"])
    try:
        with anyio.fail_after(30):
            result = await media._read(
                client, "GET", base + "/v1/videos/" + job["handle"], offer, headers,
                job_poll=True, params={"model": job["model"]},
            )
            if result.get("id", job["handle"]) != job["handle"]:
                return "failed", None
            if result.get("status") in media.PENDING:
                return "processing", None
            if result.get("status") != "completed":
                return "failed", None
            return "completed", await anyio.to_thread.run_sync(_video, job, offer, result)
    except (TimeoutError, httpx.HTTPError):
        return "processing", None
    except HTTPException as exc:
        if exc.status_code == 429 or exc.status_code >= 500:
            return "processing", None
        return "failed", None
    except (ValueError, RecursionError, OverflowError):
        return "failed", None


async def _poll(client, job_id, offers):
    account, channel = offers.key.account_id, offers.key.kind
    lease = uuid4()
    async with ledger.pool().acquire() as conn, conn.transaction():
        job = await _lock(conn, job_id, account, channel)
        if not job:
            raise HTTPException(404, "Video job not found")
        offer = media._service(offers, job["model"], "video")
        if job["status"] in ("expired", "failed"):
            return _response(job, job["status"])
        if job["expired"]:
            if job["status"] == "completed":
                raise HTTPException(410, "Video retrieval period ended")
            await _finish(conn, job, "expired")
            return _response(job, "expired")
        if job["status"] == "queued" or job["busy"]:
            if job["status"] == "completed":
                raise HTTPException(429, "Retrieval in progress", headers=RETRY)
            return _response(job, job["status"])
        # A crashed poller loses its lease. A late reply cannot settle a new lease.
        await conn.execute(
            """UPDATE inferia_hosted.video_jobs SET lease=$2, poll_after=now()+interval '45 seconds'
               WHERE request_id=$1""", job_id, lease,
        )

    status, output = await _fetch(client, job, offer)
    response, digest = output or (None, None)
    async with ledger.pool().acquire() as conn, conn.transaction():
        current = await _lock(conn, job_id, account, channel)
        if not current or current["lease"] != lease:
            raise HTTPException(409, "Another poll took over", headers=RETRY)
        replay = current["status"] == "completed"
        if current["expired"] and not replay:
            await _finish(conn, current, "expired")
            return _response(current, "expired")
        if replay or status == "processing":
            await conn.execute(
                """UPDATE inferia_hosted.video_jobs SET lease=NULL, poll_after=now()+interval '2 seconds'
                   WHERE request_id=$1""", job_id,
            )
        else:
            await _finish(conn, current, status, digest)
    if replay:
        if status == "processing":
            raise HTTPException(503, "Video temporarily unavailable", headers=RETRY)
        if current["expired"] or digest != current["result_digest"]:
            raise HTTPException(410, "Video unavailable")
    if response is None:
        return _response(current, status)
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "X-Hosted-Request-ID": str(job_id),
                             "X-Hosted-Charge-Micros": str(current["reserved_micros"])})
    return response


@router.post(PATH)
@router.get(PATH)
async def video_job(request: Request):
    slots = request.app.state.hosted_service_slots
    if slots.locked():
        raise HTTPException(429, "Service busy", headers=RETRY)
    async with slots:
        offers = await access(request)
        key = offers.key
        client = request.app.state.hosted_client
        if request.method == "POST":
            if not request.headers.get("idempotency-key", "").strip():
                raise HTTPException(400, "Idempotency-Key is required")
            job_id = operation_id(request, key.account_id)
            try:
                with anyio.fail_after(30):
                    offer, options = await media._prepare(request, offers, "video")
            except TimeoutError:
                raise HTTPException(408, "Request upload timed out") from None
            if not offer.async_jobs:
                raise HTTPException(404, "Async video unavailable")
            limits = request.app.state.hosted_video_limits
            if await _reserve(job_id, key, offer, options["json"]["prompt"], limits):
                return await _submit(client, job_id, key.account_id, key.kind, offer, options)
        else:
            try:
                job_id = UUID(request.query_params.get("id", ""))
            except ValueError:
                raise HTTPException(400, "Expected a video job ID") from None
        return await _poll(client, job_id, offers)
