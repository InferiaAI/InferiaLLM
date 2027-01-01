"""Video jobs for diffusion and OpenAI-compatible video servers."""

import base64
import hmac
import json
import re
import secrets
import time
from functools import partial

import jwt
from fastapi import HTTPException

from inference.config import Settings, settings
from ..pipeline import Pipeline, RequestContext
from ..rate_limiter import rate_limiter
from ..service import GatewayService
from .media import generate, media_json, media_output

_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")
_ACTIVE = {"queued", "pending", "processing", "in_progress", "running"}
_NATIVE = {"openai", "vllm-omni"}
# Never sign with the public development default. A local, unconfigured
# process loses its handles on restart. Replicas share INTERNAL_API_KEY.
_LOCAL_SECRET = secrets.token_bytes(32)


def _signing_key(ctx: RequestContext) -> bytes:
    # Scope jobs to the authorized account/key and the approved deployment.
    # Replicas can validate an ID without holding a local table of running jobs.
    if not ctx.user_context_id or not ctx.deployment_id:
        raise HTTPException(502, "Incomplete video deployment context")
    scope = [
        "video-job-v1",
        ctx.org_id,
        ctx.user_context_id,
        ctx.sandbox,
        ctx.deployment_id,
        ctx.model,
        ctx.body["model"],
        ctx.engine,
    ]
    key = settings.api_gateway_internal_key
    secret = (
        key.encode()
        if key and key != Settings.model_fields["api_gateway_internal_key"].default
        else _LOCAL_SECRET
    )
    return hmac.digest(secret, json.dumps(scope, default=str).encode(), "sha256")


def _read_job(ctx: RequestContext, token: str) -> str:
    if len(token) <= 600:
        try:
            data = jwt.decode(
                token, _signing_key(ctx), algorithms=["HS256"], options={"require": ["exp", "job"]}
            )
            if isinstance(data["job"], str) and _JOB_ID.fullmatch(data["job"]):
                return data["job"]
        except jwt.PyJWTError:
            pass
    raise HTTPException(404, "Video job not found")


def _video_path(ctx: RequestContext, operation: str = "video_generation") -> str:
    # Worker authentication only covers /v1/*. The worker adds the legacy
    # diffusion prefix on the private hop to its model container.
    path = ctx.adapter.get_endpoint_path(operation)
    return path.removeprefix("/generate") if ctx.deployment.get("inference_token") else path


async def _request(ctx: RequestContext, path: str, **options):
    # Accept either a service origin, a versioned API base or the create URL.
    endpoint = re.sub(
        r"(?:/generate)?/v1(?:/videos(?:/(?:generations|edits|extensions))?)?$",
        "",
        ctx.endpoint_url.rstrip("/"),
    )
    return await GatewayService.call_upstream_raw(
        endpoint,
        path,
        ctx.provider_headers,
        **options,
        concurrency_key=ctx.concurrency_key,
        resolve_names=ctx.resolve_names,
        timeout=settings.upstream_video_timeout_seconds,
    )


async def _result(
    ctx: RequestContext, item: dict, job: str | None = None, handle: str | None = None
) -> dict:
    status = item.get("status")
    if status in ("failed", "cancelled", "canceled"):
        return {"status": "failed", "error": "Video generation failed"}
    if status is not None and (
        not isinstance(status, str) or status not in _ACTIVE | {"completed"}
    ):
        raise HTTPException(502, "Unrecognized video status")
    job_id = item.get("id", job)
    if job_id is not None and (
        not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id) or (job and job_id != job)
    ):
        raise HTTPException(502, "Invalid video job ID")
    value = (
        item.get("b64_json")
        or item.get("video")
        or item.get("output")
        or item.get("video_url")
        or item.get("url")
    )
    if status in _ACTIVE or (job_id and status is None and not value):
        if not job_id:
            raise HTTPException(502, "Missing video job ID")
        handle = handle or jwt.encode(
            {"job": job_id, "exp": int(time.time()) + 86400},
            _signing_key(ctx),
            algorithm="HS256",
        )
        return {"status": "processing" if status == "running" else status or "queued", "id": handle}

    if ctx.engine in _NATIVE and job_id and not value:
        content = await _request(ctx, f"/v1/videos/{job_id}/content", method="GET")
        if (
            content.headers.get("content-type", "").partition(";")[0].lower()
            not in {"video/mp4", "application/octet-stream"}
            or content.content[4:8] != b"ftyp"
        ):
            raise HTTPException(502, "Expected an MP4 video")
        output = {"b64_json": base64.b64encode(content.content).decode("ascii")}
    else:
        output = media_output(value, "video")
    return {"status": "completed", "data": [output]}


async def _send(ctx: RequestContext, operation: str, uploads: dict) -> dict:
    count = ctx.body.get("n", 1)
    if ctx.engine in _NATIVE:
        if operation != "video_generation" or count != 1:
            raise HTTPException(400, "This video provider supports single generations only")
        # Force multipart even for text-only input. Never pass a URL as a reference.
        files = {
            k: (None, str(ctx.body[k]))
            for k in ("model", "prompt", "size", "seconds")
            if k in ctx.body
        }
        response = await _request(ctx, "/v1/videos", files={**files, **uploads})
    else:
        response = await _request(
            ctx, _video_path(ctx, operation), json_body=ctx.adapter.transform_request(ctx.body)
        )
    result = media_json(response)
    if "data" not in result:
        return await _result(ctx, result)
    items = result["data"]
    if (
        not isinstance(items, list)
        or not 0 < len(items) <= count
        or not all(isinstance(item, dict) for item in items)
    ):
        raise HTTPException(502, "Invalid video results")
    outputs = [await _result(ctx, item) for item in items]
    if len(outputs) == 1:
        return outputs[0]
    return {"data": [item["data"][0] if "data" in item else item for item in outputs]}


class VideoHandler:
    handle_generation = staticmethod(partial(generate, "video_generation", _send))
    handle_edit = staticmethod(partial(generate, "video_edit", _send))
    handle_extension = staticmethod(partial(generate, "video_extension", _send))

    @staticmethod
    async def handle_status(api_key: str, video_id: str, model: str, sandbox: bool = False):
        ctx = RequestContext(api_key=api_key, model=model, body={"model": model}, sandbox=sandbox)
        await Pipeline.resolve_context(ctx, model_type="video_generation")
        Pipeline.resolve_provider(ctx, default_engine="inferia-diffusion")
        job = _read_job(ctx, video_id)
        # A poll should never exhaust a low-RPM model's generation allowance.
        allowed, wait = rate_limiter.check_limit(f"video:{ctx.deployment_id}:{job}", 60)
        if not allowed:
            raise HTTPException(429, "Too many polls", headers={"Retry-After": str(int(wait) + 1)})
        path = _video_path(ctx).rsplit("/", 1)[0] + "/" + job
        response = await _request(ctx, path, method="GET")
        result = media_json(response)
        if isinstance(result.get("data"), list) and len(result["data"]) == 1:
            item = result["data"][0]
            if isinstance(item, dict):
                result = {**result, **item}
        return await _result(ctx, result, job, video_id)
