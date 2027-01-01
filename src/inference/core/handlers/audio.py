"""Audio request handlers: speech-to-text and text-to-speech."""

import re
import time
from typing import Dict, Literal, Optional

from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..pipeline import Pipeline, RequestContext
from ..request_logger import RequestLogger
from ..service import GatewayService
from .media import media_json

MODEL_TYPE = "audio_generation"
DEFAULT_ENGINE = "speaches"
MAX_SPEECH_CHARS = 4096  # OpenAI's limit.

# /inf shares the dashboard's origin, so never pass through e.g. text/html.
_SAFE_TYPES = {"application/json", "text/plain", "text/vtt", "application/x-subrip"}
_TRANSCRIPTION_FIELDS = {
    "language",
    "prompt",
    "response_format",
    "temperature",
    "timestamp_granularities[]",
}


class SpeechRequest(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    model: str = Field(min_length=1, max_length=256, pattern=r"\S")
    input: str = Field(min_length=1, max_length=MAX_SPEECH_CHARS, pattern=r"\S")
    voice: str | None = Field(None, pattern=r"^[a-zA-Z0-9_.+-]{1,128}$")
    response_format: Literal["mp3", "opus", "aac", "flac", "wav", "pcm"] | None = None
    speed: float | None = Field(None, ge=0.25, le=4)
    language: str | None = Field(None, max_length=64)
    instructions: str | None = Field(None, max_length=4096)


def _safe_response(resp, default_type: str) -> Response:
    ctype = (resp.headers.get("content-type") or default_type).partition(";")[0].lower()
    if ctype not in _SAFE_TYPES and not re.fullmatch(r"audio/[a-z0-9.+-]+", ctype):
        ctype = "application/octet-stream"
    return Response(
        content=resp.content, media_type=ctype, headers={"X-Content-Type-Options": "nosniff"}
    )


class AudioHandler:
    @staticmethod
    async def handle_transcription(
        api_key: str,
        model: str,
        audio: bytes,
        filename: str,
        content_type: Optional[str],
        fields: Dict[str, str],
        background_tasks: BackgroundTasks,
        ip_address: Optional[str] = None,
        sandbox: bool = False,
    ):
        if not model.strip() or len(model) > 256 or not audio:
            raise HTTPException(status_code=400, detail="Model and file are required")
        fields = {k: v for k, v in fields.items() if k in _TRANSCRIPTION_FIELDS}
        if not re.fullmatch(r"[a-zA-Z0-9_. -]{1,128}", filename):
            filename = "audio"
        if not re.fullmatch(r"(audio|video|application)/[a-zA-Z0-9.+-]+", content_type or ""):
            content_type = "application/octet-stream"

        async def send(ctx: RequestContext):
            resp = await GatewayService.call_upstream_raw(
                ctx.endpoint_url,
                ctx.adapter.get_endpoint_path("transcription"),
                ctx.provider_headers,
                files={"file": (filename, audio, content_type or "application/octet-stream")},
                data={**fields, "model": ctx.body["model"]},
                concurrency_key=ctx.concurrency_key,
                resolve_names=ctx.resolve_names,
            )
            if "json" in resp.headers.get("content-type", "").lower():
                data = media_json(resp)
                if "model" in data:
                    data["model"] = model
                return data
            return _safe_response(resp, "text/plain")

        return await AudioHandler._handle(
            api_key,
            {"model": model},
            "transcription",
            send,
            log_payload={"model": model, "file": filename, "bytes": len(audio), **fields},
            background_tasks=background_tasks,
            ip_address=ip_address,
            sandbox=sandbox,
        )

    @staticmethod
    async def handle_speech(
        api_key: str,
        body: Dict,
        background_tasks: BackgroundTasks,
        ip_address: Optional[str] = None,
        sandbox: bool = False,
    ):
        try:
            body = SpeechRequest.model_validate(body).model_dump(exclude_none=True)
        except ValidationError as exc:
            field = exc.errors(include_input=False)[0]["loc"][0]
            raise HTTPException(400, f"Invalid {field}") from None

        async def send(ctx: RequestContext):
            return await GatewayService.call_upstream_raw(
                ctx.endpoint_url,
                ctx.adapter.get_endpoint_path("speech"),
                ctx.provider_headers,
                json_body=ctx.body,
                concurrency_key=ctx.concurrency_key,
                resolve_names=ctx.resolve_names,
            )

        resp = await AudioHandler._handle(
            api_key,
            body,
            "speech",
            send,
            log_payload=body,
            background_tasks=background_tasks,
            ip_address=ip_address,
            sandbox=sandbox,
        )
        return _safe_response(resp, "audio/mpeg")

    @staticmethod
    async def _handle(
        api_key,
        body,
        request_type,
        send,
        *,
        log_payload,
        background_tasks,
        ip_address,
        sandbox,
    ):
        requested_model = body["model"]
        ctx = RequestContext(
            api_key=api_key,
            body=dict(body),
            model=requested_model,
            sandbox=sandbox,
            ip_address=ip_address,
            background_tasks=background_tasks,
            start_time=time.time(),
        )
        await Pipeline.resolve_context(ctx, model_type=MODEL_TYPE)
        engine = ctx.deployment.get("engine")
        if engine == "vllm-omni" and request_type == "transcription":
            raise HTTPException(400, "This deployment supports speech generation only")
        if engine == "vllm" and request_type == "speech":
            raise HTTPException(400, "This deployment supports transcription only")
        await Pipeline.check_rate_limit(ctx)
        await Pipeline.check_quota(ctx)
        Pipeline.resolve_provider(ctx, default_engine=DEFAULT_ENGINE)

        status_code = 200
        try:
            return await send(ctx)
        except HTTPException as e:
            status_code = e.status_code
            raise
        except Exception:
            status_code = 500
            raise
        finally:
            await RequestLogger.log_response(
                background_tasks,
                deployment_id=ctx.deployment_id,
                user_id=ctx.user_context_id,
                org_id=ctx.org_id,
                model=requested_model,
                request_payload=log_payload,
                start_time=ctx.start_time,
                request_type=request_type,
                applied_policies=ctx.applied_policies,
                log_payloads=ctx.log_payloads,
                ip_address=ip_address,
                status_code=status_code,
            )
