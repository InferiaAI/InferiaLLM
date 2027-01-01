"""Shared validation, admission and accounting for image and video requests."""

import base64
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from ..pipeline import Pipeline, RequestContext
from ..request_logger import RequestLogger
from ..worker_routing import echo_requested_model


class MediaRequest(BaseModel):
    # Only these options reach the provider. Credentials, output paths and
    # arbitrary engine options are never supplied by a caller.
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
    prompt: str | None = Field(None, max_length=32000)
    negative_prompt: str | None = Field(None, max_length=32000)
    n: int = Field(1, ge=1, le=4)
    size: str | None = Field(None, max_length=10)
    response_format: Literal["url", "b64_json"] | None = None
    quality: str | None = Field(None, max_length=32)
    style: str | None = Field(None, max_length=64)
    mode: str | None = Field(None, max_length=64)
    scheduler: str | None = Field(None, max_length=64)
    step: int | None = Field(None, ge=1, le=250)
    num_inference_steps: int | None = Field(None, ge=1, le=250)
    true_cfg_scale: float | None = Field(None, ge=0, le=100)
    seed: int | None = Field(None, ge=-1, le=2**63 - 1)
    strength: float | None = Field(None, ge=0, le=1)
    seconds: int | None = Field(None, ge=4, le=20)
    image: str | None = None
    mask: str | None = None
    video: str | None = None
    input_reference: str | None = None


_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_FILES = {
    "image_edit": {"image", "mask"},
    "image_variations": {"image"},
    "video_generation": {"input_reference"},
    "video_edit": {"video"},
    "video_extension": {"video"},
}


def _payload(body: dict, operation: str) -> dict:
    try:
        options = MediaRequest.model_validate(body)
    except ValidationError as exc:
        field = exc.errors(include_input=False)[0]["loc"][0]
        raise HTTPException(400, f"Invalid {field}") from None
    if operation not in {"image_variations", "video_edit"} and not (options.prompt or "").strip():
        raise HTTPException(400, "A prompt is required")
    if operation in {"image_edit", "image_variations"} and not options.image:
        raise HTTPException(400, "An image is required")
    if operation in {"video_edit", "video_extension"} and not options.video:
        raise HTTPException(400, "A video is required")
    if operation.startswith("video") and options.n > 2:
        raise HTTPException(400, "Request at most two videos")
    if options.size is not None and options.size != "auto":
        if (
            not re.fullmatch(r"[1-9][0-9]{0,3}x[1-9][0-9]{0,3}", options.size)
            or max(map(int, options.size.split("x"))) > 4096
        ):
            raise HTTPException(400, "Use WIDTHxHEIGHT with each dimension up to 4096")
    payload = options.model_dump(exclude_unset=True, exclude_none=True)
    files = {"image", "mask", "video", "input_reference"}.intersection(payload)
    if files - _FILES.get(operation, set()):
        raise HTTPException(400, "Unsupported input file for this operation")
    return payload


def _decode(value: str, field: str) -> tuple[str, bytes, str]:
    """Accept only inline raster images and short clips, never a remote URL."""
    data = value.partition(",")[2] if value.startswith("data:") else value
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise HTTPException(400, f"Invalid base64 in {field}") from None
    if len(raw) > 16 << 20:
        raise HTTPException(413, "Input file exceeds 16 MiB")
    if field == "video":
        if raw[4:8] == b"ftyp":
            mime = "video/mp4"
        elif raw.startswith(b"\x1a\x45\xdf\xa3"):
            mime = "video/webm"
        else:
            raise HTTPException(400, "Use MP4 or WebM video")
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise HTTPException(400, "Use PNG, JPEG or WebP images")
    if data != value and not value.startswith(f"data:{mime};base64,"):
        raise HTTPException(400, "File type does not match content")
    return data, raw, mime


def media_json(response) -> dict:
    try:
        result = response.json()
    except (ValueError, RecursionError):
        raise HTTPException(502, "Invalid media response") from None
    if not isinstance(result, dict):
        raise HTTPException(502, "Invalid media response")
    return result


def media_output(value: object, kind: str) -> dict:
    """A provider can return inline content or an HTTPS link. Never fetch a link."""
    if not isinstance(value, str) or not value:
        raise HTTPException(502, f"Missing {kind} content")
    url_key = "video_url" if kind == "video" else "url"
    if value.startswith("https://"):
        try:
            url = urlsplit(value)
            if url.hostname and url.username is None and url.password is None:
                return {url_key: value}
        except ValueError:
            pass
        raise HTTPException(502, f"Invalid {kind} link")
    if value.startswith("data:"):
        types = (
            ("video/mp4", "video/webm")
            if kind == "video"
            else ("image/png", "image/jpeg", "image/webp")
        )
        if not any(value.startswith(f"data:{mime};base64,") for mime in types):
            raise HTTPException(502, f"Unexpected {kind} content type")
        start = value.index(",") + 1
    else:
        start = 0
    if (len(value) - start) % 4 or not _BASE64.fullmatch(value, start):
        raise HTTPException(502, f"Invalid {kind} content")
    return {url_key if start else "b64_json": value}


async def generate(
    operation: str,
    send,
    api_key: str,
    body: dict,
    background_tasks: BackgroundTasks,
    ip_address: str | None = None,
    sandbox: bool = False,
):
    payload = _payload(body, operation)
    ctx = RequestContext(
        api_key=api_key,
        body=payload,
        model=payload["model"],
        sandbox=sandbox,
        ip_address=ip_address,
        background_tasks=background_tasks,
    )
    await Pipeline.resolve_context(ctx, model_type=operation.split("_")[0] + "_generation")
    await Pipeline.check_rate_limit(ctx)
    await Pipeline.check_quota(ctx)
    default = "localai" if operation == "image_generation" else "inferia-diffusion"
    Pipeline.resolve_provider(ctx, default_engine=default)
    status_code = 500
    try:
        uploads = {}
        for field in _FILES.get(operation, set()).intersection(payload):
            payload[field], raw, mime = _decode(payload[field], field)
            uploads[field] = ("input." + mime.split("/")[1], raw, mime)
        result = await send(ctx, operation, uploads)
        if result.get("status") == "failed":
            raise HTTPException(502, "Generation failed")
        status_code = 200
        return echo_requested_model(result, ctx.model)
    except HTTPException as exc:
        status_code = exc.status_code
        raise
    finally:
        await RequestLogger.log_response(
            background_tasks,
            deployment_id=ctx.deployment_id,
            user_id=ctx.user_context_id,
            org_id=ctx.org_id,
            model=ctx.model,
            request_payload={
                k: v for k, v in payload.items() if k not in _FILES.get(operation, ())
            },
            start_time=ctx.start_time,
            request_type=operation,
            applied_policies=ctx.applied_policies,
            log_payloads=ctx.log_payloads,
            ip_address=ip_address,
            status_code=status_code,
            n_items=payload.get("n", 1),
        )
