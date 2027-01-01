"""Authenticated catalog access and token-metered text chat."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4, uuid5

import anyio
import httpx
import yaml
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError

from . import ledger
from .accounts import no_store
from .offer import Offer, ServiceOffer, Strict

router = APIRouter(prefix="/hosted", dependencies=[Depends(no_store)])
log = logging.getLogger(__name__)
MAX_BODY_BYTES = 256 * 1024


def load_models() -> dict[str, Offer | ServiceOffer]:
    path = Path(os.environ["INFERIA_HOSTED_MODELS_FILE"])
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("Expected a list of published models")
    models = {}
    for row in data:
        schema = ServiceOffer if isinstance(row, dict) and "task" in row else Offer
        offer = schema.model_validate(row)
        if offer.id in models or (isinstance(offer, Offer) and
                                  offer.max_output_tokens + int(offer.shared_context) > offer.max_input_tokens):
            raise ValueError("Duplicate model or output limit exceeds context length")
        if not os.environ.get(offer.service_key_env, "").strip():
            raise ValueError(f"Missing serving credential for {offer.id}")
        if isinstance(offer, Offer) and offer.candidate:
            key = os.environ.get(offer.candidate.service_key_env, "").strip()
            if not key or key == os.environ[offer.service_key_env].strip():
                raise ValueError(f"Missing or repeated candidate credential for {offer.id}")
        models[offer.id] = offer
    return models


class Message(Strict):
    role: Literal["assistant", "user", "system"]
    content: str


class Options(Strict):
    include_usage: bool = True


class Chat(Strict):
    model: str
    messages: list[Message] = Field(min_length=1, max_length=256)
    max_tokens: int | None = Field(None, gt=0)
    temperature: float | None = Field(None, ge=0, le=2)
    stream: bool = False
    stream_options: Options | None = None


@dataclass(frozen=True)
class Catalog:
    """Check one requested model in constant time. Only discovery lists all offers."""

    models: dict[str, Offer | ServiceOffer]
    kind: str

    def get(self, name: str):
        offer = self.models.get(name)
        if offer and ((self.kind == "distributor" and offer.distributor)
                      or (self.kind == "customer" and offer.public)):
            return offer
        return None

    def values(self):
        return (offer for name in self.models if (offer := self.get(name)) is not None)


async def access(request: Request) -> tuple[UUID, Catalog]:
    auth = request.headers.get("authorization", "").split()
    if len(auth) != 2 or auth[0].lower() != "bearer":
        raise HTTPException(401, "A hosted API key is required")
    account, kind = await ledger.authorize(auth[1])
    return account, Catalog(request.app.state.hosted_models, kind)


@router.get("/catalog")
async def catalog(request: Request):
    return {
        "signup_mode": await ledger.signup_mode(ledger.pool()),
        "support_email": request.app.state.hosted_support_email,
        "data": [
            {
                "id": m.id,
                "name": m.name,
                "region": m.region,
                "max_input_tokens": m.max_input_tokens,
                "max_output_tokens": m.max_output_tokens,
                "shared_context": m.shared_context,
                "input_micros_per_million": m.input_micros_per_million,
                "output_micros_per_million": m.output_micros_per_million,
                "input_usd_per_million": m.input_micros_per_million / 1_000_000,
                "output_usd_per_million": m.output_micros_per_million / 1_000_000,
            }
            for m in request.app.state.hosted_models.values()
            if m.public and isinstance(m, Offer)
        ],
        "services": [m.listing() for m in request.app.state.hosted_models.values()
                     if m.public and isinstance(m, ServiceOffer)],
    }


@router.get("/v1/models")
async def models(request: Request):
    _, offers = await access(request)
    return {"data": [offer.feed() for offer in offers.values() if isinstance(offer, Offer)]}


@router.get("/v1/services")
async def services(request: Request):
    _, offers = await access(request)
    return {"data": [offer.listing() for offer in offers.values() if isinstance(offer, ServiceOffer)]}


def operation_id(request: Request, account: UUID) -> UUID:
    retry_key = request.headers.get("idempotency-key")
    if retry_key is not None and not 1 <= len(retry_key) <= 128:
        raise HTTPException(400, "Invalid Idempotency-Key")
    return uuid5(account, retry_key) if retry_key else uuid4()


async def _settle(operation: UUID, offer: Offer, usage: object, limit: int):
    if not isinstance(usage, dict):
        raise ValueError("No final engine usage")
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if (type(prompt) is not int or type(completion) is not int or
            not 0 <= prompt <= offer.max_input_tokens or not 0 <= completion <= limit or
            (offer.shared_context and prompt + completion > offer.max_input_tokens)):
        raise ValueError("Invalid engine usage")
    charge = offer.charge(prompt, completion)
    with anyio.CancelScope(shield=True):
        await ledger.settle(operation, charge, prompt, completion)
    return charge


async def _stream(response, operation, offer, limit):
    usage = None
    try:
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                await _settle(operation, offer, usage, limit)
                yield b"data: [DONE]\n\n"
                return
            event = json.loads(payload)
            if "error" in event:
                break
            if event.get("usage") is not None:
                usage = event["usage"]
            event["model"] = offer.id
            yield f"data: {json.dumps(event, separators=(',', ':'))}\n\n".encode()
    except Exception:
        log.warning("Hosted stream incomplete, check reservation %s", operation)
    finally:
        with anyio.CancelScope(shield=True):
            await response.aclose()
    yield b'data: {"error":{"message":"Stream interrupted. Check the request ID before retrying."}}\n\n'


@router.post("/v1/chat/completions")
async def chat(request: Request, http_response: Response):
    account, offers = await access(request)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Request too large")
        data.extend(chunk)
    try:
        body = Chat.model_validate_json(data)
    except ValidationError:
        raise HTTPException(400, "Expected a supported text chat request") from None
    offer = offers.get(body.model)
    if not isinstance(offer, Offer):
        raise HTTPException(404, "Model unavailable")
    limit = body.max_tokens or offer.max_output_tokens
    if limit > offer.max_output_tokens:
        raise HTTPException(400, "Output limit exceeds model allowance")
    operation = operation_id(request, account)
    url = f'http://127.0.0.1:{int(os.getenv("APP_PORT", "8000"))}/inf/v1/chat/completions'
    client = request.app.state.hosted_client
    payload = body.model_dump(exclude_none=True, exclude={"stream_options"})
    payload["model"], key_env = offer.route(account, offers.kind)
    payload["max_tokens"] = limit
    if body.stream:
        payload["stream_options"] = {"include_usage": True}
    upstream = client.build_request("POST", url, json=payload, headers={
        "Authorization": f"Bearer {os.environ[key_env]}",
        "X-Request-ID": str(operation),
    })
    # Reserve the full configured context ceiling. The engine must enforce it.
    await ledger.reserve(account, operation, offer.id, offer.charge(offer.max_input_tokens, limit))
    try:
        response = await client.send(upstream, stream=body.stream)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        await ledger.settle(operation, 0, 0, 0)
        raise HTTPException(503, "Inference service unavailable") from None
    except httpx.HTTPError:
        raise HTTPException(502, f"Inference interrupted. Check reservation {operation}") from None
    if response.status_code != 200:
        await response.aclose()
        if 400 <= response.status_code < 500:
            await ledger.settle(operation, 0, 0, 0)
        code = response.status_code if response.status_code in (400, 413, 422, 429) else 502
        raise HTTPException(code, f"Inference unavailable. Request {operation}")
    if body.stream:
        return StreamingResponse(_stream(response, operation, offer, limit),
                                 media_type="text/event-stream",
                                 headers={"X-Hosted-Request-ID": str(operation), "Cache-Control": "no-store"})
    try:
        result = response.json()
        charge = await _settle(operation, offer, result.get("usage"), limit)
    except (AttributeError, ValueError):
        raise HTTPException(502, f"Invalid usage. Check reservation {operation}") from None
    result["model"] = offer.id
    http_response.headers["X-Hosted-Request-ID"] = str(operation)
    http_response.headers["X-Hosted-Charge-Micros"] = str(charge)
    return result
