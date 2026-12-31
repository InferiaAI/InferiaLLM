"""Customer and distributor access to explicitly published text models."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4, uuid5

import anyio
import httpx
import yaml
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import ledger

router = APIRouter(prefix="/hosted")
log = logging.getLogger(__name__)
MAX_BODY_BYTES = 256 * 1024


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Offer(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}$")
    name: str = Field(min_length=1, max_length=150)
    service_key_env: str = Field(pattern=r"^INFERIA_SERVING_[A-Z0-9_]+$")
    max_input_tokens: int = Field(ge=1, le=10_000_000)
    max_output_tokens: int = Field(ge=1, le=1_000_000)
    input_micros_per_million: int = Field(ge=0, le=10**10)
    output_micros_per_million: int = Field(ge=0, le=10**10)
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    region: str = Field(min_length=1, max_length=64)
    distributor: bool
    public: bool

    def charge(self, prompt: int, completion: int) -> int:
        # Round once per request, to the next whole millionth of a dollar.
        return (prompt * self.input_micros_per_million +
                completion * self.output_micros_per_million + 999_999) // 1_000_000

    def price(self, kind: str) -> dict:
        micros = (self.input_micros_per_million if kind == "prompt"
                  else self.output_micros_per_million)
        return {"type": kind, "unit": "token", "cost_usd": f"0.{micros:012d}"}

    def feed(self):
        return {
            "schema_version": "2.4", "id": self.id, "name": self.name,
            "input_modalities": [{
                "type": "text",
                "supported_inputs": {"max_context_length": {"value": self.max_input_tokens, "unit": "token"}},
                "pricing": [self.price("prompt")],
            }],
            "output_modalities": [{
                "type": "text", "streaming": True,
                "max_length": {"value": self.max_output_tokens, "unit": "token"},
                "supported_parameters": {
                    "temperature": {"type": "range", "min": 0, "max": 2},
                    "max_tokens": {"type": "integer", "min": 1, "max": self.max_output_tokens, "unit": "token"},
                },
                "pricing": [self.price("completion")],
            }],
            "datacenters": [{"country_code": self.country_code, "region": self.region}],
        }


def load_models() -> dict[str, Offer]:
    path = Path(os.environ["INFERIA_HOSTED_MODELS_FILE"])
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("Expected a list of published models")
    models = {}
    for row in data:
        offer = Offer.model_validate(row)
        if offer.id in models or offer.max_output_tokens > offer.max_input_tokens:
            raise ValueError("Duplicate model or output limit exceeds context length")
        if not os.environ.get(offer.service_key_env, "").strip():
            raise ValueError(f"Missing serving credential for {offer.id}")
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


async def _access(request: Request):
    auth = request.headers.get("authorization", "").split()
    if len(auth) != 2 or auth[0].lower() != "bearer":
        raise HTTPException(401, "A hosted API key is required")
    account = await ledger.authorize(auth[1])
    kind = await ledger.account_kind(account)
    offers = {
        name: model for name, model in request.app.state.hosted_models.items()
        if (kind == "distributor" and model.distributor) or (kind == "customer" and model.public)
    }
    return account, offers


@router.get("/catalog")
async def catalog(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"signup_mode": await ledger.signup_mode(ledger.pool()), "data": [{
        "id": m.id, "max_input_tokens": m.max_input_tokens, "max_output_tokens": m.max_output_tokens,
        "input_usd_per_million": m.input_micros_per_million / 1_000_000,
        "output_usd_per_million": m.output_micros_per_million / 1_000_000,
    } for m in request.app.state.hosted_models.values() if m.public]}


@router.get("/v1/models")
async def models(request: Request):
    _, offers = await _access(request)
    return {"data": [offer.feed() for offer in offers.values()]}


async def _settle(operation: UUID, offer: Offer, usage: object, limit: int):
    if not isinstance(usage, dict):
        raise ValueError("No final engine usage")
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if (type(prompt) is not int or type(completion) is not int or
            not 0 <= prompt <= offer.max_input_tokens or not 0 <= completion <= limit):
        raise ValueError("Invalid engine usage")
    with anyio.CancelScope(shield=True):
        await ledger.settle(operation, offer.charge(prompt, completion), prompt, completion)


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
async def chat(request: Request):
    account, offers = await _access(request)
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
    if not offer:
        raise HTTPException(404, "Model unavailable")
    limit = body.max_tokens or offer.max_output_tokens
    if limit > offer.max_output_tokens:
        raise HTTPException(400, "Output limit exceeds model allowance")
    retry_key = request.headers.get("idempotency-key")
    if retry_key is not None and not 1 <= len(retry_key) <= 128:
        raise HTTPException(400, "Invalid Idempotency-Key")
    operation = uuid5(UUID(str(account)), retry_key) if retry_key else uuid4()
    url = f'http://127.0.0.1:{int(os.getenv("APP_PORT", "8000"))}/inf/v1/chat/completions'
    client = request.app.state.hosted_client
    payload = body.model_dump(exclude_none=True, exclude={"stream_options"})
    payload["max_tokens"] = limit
    if body.stream:
        payload["stream_options"] = {"include_usage": True}
    upstream = client.build_request("POST", url, json=payload, headers={
        "Authorization": f"Bearer {os.environ[offer.service_key_env]}",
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
        await _settle(operation, offer, result.get("usage"), limit)
    except (AttributeError, ValueError):
        raise HTTPException(502, f"Invalid usage. Check reservation {operation}") from None
    result["model"] = offer.id
    return result
