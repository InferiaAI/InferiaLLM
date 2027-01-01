"""Fixed prices for a single bounded result, with the same ledger as chat."""
from __future__ import annotations

import base64
import json
import math
import os
import re

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from common.documents import validate_ranking
from common.media import pcm_wave, validate_image, validate_mp4

from . import ledger
from .accounts import no_store
from .offer import SERVICE_PATHS, ServiceOffer
from .proxy import access, operation_id

router = APIRouter(prefix="/hosted", dependencies=[Depends(no_store)])
MAX_UPLOAD = 8 * 1024 * 1024
PENDING = ("queued", "pending", "processing", "in_progress")
JOB_HANDLE = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,599}")
MAX_RESULT = {"ocr": 256 << 10, "rerank": 64 << 10,
              "video": 16 << 20, "image": 8 << 20, "speech": 8 << 20,
              "embedding": 1 << 20, "transcription": 256 << 10}


def _service(offers, model, task):
    offer = offers.get(model) if isinstance(model, str) else None
    if not isinstance(offer, ServiceOffer) or offer.task != task:
        raise HTTPException(404, "Model unavailable for this operation")
    return offer


async def _body(request, limit):
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > limit:
            raise HTTPException(413, "Request too large")
        raw.extend(part)
    return raw


async def _recording(audio, seconds):
    try:
        return await anyio.to_thread.run_sync(pcm_wave, audio, seconds)
    except ValueError:
        raise HTTPException(400, f"Expected 16-bit PCM WAV up to {seconds} seconds") from None


def _page(data: bytes) -> str:
    mime = validate_image(data)
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


async def _upload(request, offers, task):
    # Bound the entire multipart envelope, even when there is no Content-Length.
    raw = await _body(request, MAX_UPLOAD)

    async def receive():
        return {"type": "http.request", "body": bytes(raw), "more_body": False}

    limited = Request(request.scope, receive)
    async with limited.form(max_files=1, max_fields=1, max_part_size=1024) as form:
        upload = form.get("file")
        if set(form) != {"file", "model"} or not isinstance(upload, UploadFile):
            raise HTTPException(400, "Send a model and one file")
        offer = _service(offers, form.get("model"), task)
        if task == "ocr":
            try:
                image = await anyio.to_thread.run_sync(_page, await upload.read())
            except ValueError:
                raise HTTPException(400, "Use a PNG or JPEG up to 4096 pixels per side") from None
            return offer, {"json": {"model": offer.id, "image": image, "max_tokens": offer.max_page_tokens}}
        audio = await _recording(await upload.read(), offer.seconds)
    return offer, {"data": {"model": offer.id}, "files": {"file": ("audio.wav", audio, "audio/wav")}}


def _valid_text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and not re.search(r"[\ud800-\udfff]", value))


def _search(data, offers):
    if (not isinstance(data, dict) or not {"model", "query", "documents"} <= data.keys()
            or data.keys() - {"model", "query", "documents", "top_n"}):
        raise HTTPException(400, "Send model, query, documents and optionally top_n")
    offer = _service(offers, data["model"], "rerank")
    documents = data["documents"]
    if not isinstance(documents, list) or not 1 <= len(documents) <= offer.max_documents:
        raise HTTPException(400, f"Send 1 to {offer.max_documents} documents")
    if not all(_valid_text(text, offer.max_characters) for text in [data["query"], *documents]):
        raise HTTPException(400, f"Each input must have 1 to {offer.max_characters} characters")
    count = data.setdefault("top_n", len(documents))
    if type(count) is not int or not 1 <= count <= len(documents):
        raise HTTPException(400, "Choose top_n between 1 and the document count")
    return offer, {"json": data}


async def _prepare(request, offers, task):
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if task in ("transcription", "ocr"):
        if media_type != "multipart/form-data":
            raise HTTPException(415, "Use a multipart upload")
        return await _upload(request, offers, task)
    if media_type != "application/json":
        raise HTTPException(415, "Use application/json")
    try:
        data = json.loads(await _body(request, (1 << 20) if task == "rerank" else (32 << 10)))
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid JSON") from None
    if task == "rerank":
        return _search(data, offers)
    field = "prompt" if task in {"image", "video"} else "input"
    if not isinstance(data, dict) or set(data) != {"model", field}:
        raise HTTPException(400, f"Send only model and {field}")
    offer = _service(offers, data["model"], task)
    value = data[field]
    if not _valid_text(value, offer.max_characters):
        raise HTTPException(400, f"Send 1 to {offer.max_characters} characters")
    if task == "speech":
        data.update(voice=offer.voice, response_format="wav")
    elif task == "image":
        data.update(size=offer.size, response_format="b64_json", n=1)
    elif task == "video":
        data.update(size=offer.size, seconds=offer.seconds)
    return offer, {"json": data}


async def _read(client, method, url, offer, headers, *, job_poll=False, **options):
    limit = MAX_RESULT[offer.task]
    async with client.stream(method, url, headers=headers, **options) as upstream:
        if upstream.status_code not in (200, 201, 202):
            status = upstream.status_code
            if job_poll and status in (401, 403, 404, 410):
                raise HTTPException(404, "Job unavailable")
            raise HTTPException(status if status in (400, 413, 422, 429) else 502, "Request declined by service")
        if upstream.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("Unexpected content encoding")
        result = bytearray()
        async for part in upstream.aiter_bytes():
            if len(result) + len(part) > limit:
                raise ValueError("Result too large")
            result.extend(part)
        if offer.task == "speech":
            audio = await anyio.to_thread.run_sync(pcm_wave, result, limit // 16000)
            return Response(audio, media_type="audio/wav")
        payload = await anyio.to_thread.run_sync(json.loads, result)
        if not isinstance(payload, dict):
            raise ValueError("Missing result")
        return payload


def _output(offer, result, options):
    # Construct a new response. Never return provider credentials, metadata,
    # arbitrary links, or a service's untrusted content type to portal clients.
    if offer.task == "speech":
        return result
    if offer.task == "ocr":
        if result.get("truncated") is True:
            raise HTTPException(422, "Page exceeds the output limit. Split it into smaller sections.")
        if result.get("truncated") is not False or not _valid_text(result.get("text"), 16384):
            raise ValueError("Incomplete page")
        return JSONResponse({"model": offer.id, "text": result["text"], "truncated": False})
    if offer.task == "rerank":
        sent = options["json"]
        ranked = validate_ranking(result.get("results"), len(sent["documents"]), sent["top_n"])
        return JSONResponse({"model": offer.id, "results": ranked})
    if offer.task == "transcription":
        text = result.get("text")
        if not isinstance(text, str):
            raise ValueError("Missing transcript")
        return JSONResponse({"text": text})
    item = _single_result(result)
    if offer.task == "embedding":
        vector = item.get("embedding")
        if (not isinstance(vector, list) or not 1 <= len(vector) <= 65536
                or not all(type(v) in (float, int) and math.isfinite(v) for v in vector)):
            raise ValueError("Invalid embedding")
        return JSONResponse({"model": offer.id, "object": "list", "data": [
            {"index": 0, "object": "embedding", "embedding": vector}
        ]})
    data, _ = _validated_file(offer, item)
    return JSONResponse({"model": offer.id, "data": [{"b64_json": data}]})


def _single_result(result):
    items = result.get("data")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError("Expected one result")
    return items[0]


def _validated_file(offer, item):
    data = item.get("b64_json") or item.get("video_url") or item.get("url")
    if not isinstance(data, str):
        raise ValueError("Missing media")
    declared = None
    if data.startswith("data:"):
        head, _, data = data.partition(",")
        if head not in {"data:image/png;base64", "data:image/jpeg;base64", "data:video/mp4;base64"}:
            raise ValueError("Unsupported media type")
        declared = head[5:].split(";")[0]
    raw = base64.b64decode(data, validate=True)
    max_side = max(map(int, offer.size.split("x")))
    if offer.task == "image":
        actual = validate_image(raw, max_dimension=max_side)
    else:
        validate_mp4(raw, max_dimension=max_side, max_seconds=offer.seconds)
        actual = "video/mp4"
    if declared and declared != actual:
        raise ValueError("Mismatched media type")
    return data, raw


def _gateway(offer, operation):
    base = f'http://127.0.0.1:{int(os.getenv("APP_PORT", "8000"))}/inf'
    headers = {"Authorization": f"Bearer {os.environ[offer.service_key_env]}",
               "X-Request-ID": str(operation), "Accept-Encoding": "identity"}
    return base, headers


async def _generate(client, offer, options, operation):
    base, headers = _gateway(offer, operation)
    result = await _read(client, "POST", base + SERVICE_PATHS[offer.task], offer, headers, **options)
    if offer.task == "video" and result.get("status") in PENDING:
        # Only poll a job obtained during this call. A customer cannot supply
        # another account's job ID, change the service key or select the origin.
        job = result.get("id")
        if not isinstance(job, str) or not JOB_HANDLE.fullmatch(job):
            raise ValueError("Invalid job ID")
        while result.get("status") in PENDING:
            await anyio.sleep(2)
            result = await _read(client, "GET", base + "/v1/videos/" + job, offer, headers,
                                 params={"model": offer.id})
    return await anyio.to_thread.run_sync(_output, offer, result, options)


async def _run(request, task):
    offers = await access(request)
    operation = operation_id(request, offers.key.account_id)
    try:
        with anyio.fail_after(30):
            offer, options = await _prepare(request, offers, task)
    except TimeoutError:
        raise HTTPException(408, "Request upload timed out") from None
    await ledger.reserve(offers.key, operation, offer.id, offer.request_micros)
    succeeded = False
    try:
        with anyio.fail_after(120):
            response = await _generate(request.app.state.hosted_client, offer, options, operation)
        succeeded = True
    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, "Service timed out") from None
    except (ValueError, OverflowError, RecursionError, httpx.HTTPError):
        raise HTTPException(502, "No usable result from service") from None
    finally:
        # This price buys a usable result. Dispatch alone incurs no charge.
        with anyio.CancelScope(shield=True):
            await ledger.settle(operation, offer.request_micros if succeeded else 0, 0, 0)
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "X-Hosted-Request-ID": str(operation),
                             "X-Hosted-Charge-Micros": str(offer.request_micros)})
    return response


def _handler(task):
    async def handle(request: Request):
        slots = request.app.state.hosted_service_slots
        # Bound in-flight uploads and decoded responses independently of chat.
        if slots.locked():
            raise HTTPException(429, "Service busy", headers={"Retry-After": "2"})
        async with slots:
            return await _run(request, task)

    return handle


for task, path in SERVICE_PATHS.items():
    router.add_api_route(path, _handler(task), methods=["POST"], name="hosted_" + task)
