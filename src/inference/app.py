"""
Inference Service - Client-Facing API
Proxies requests to the Filtration service for security and policy enforcement,
then routes to the actual model provider.
"""

import json
import os
import re
from typing import Optional
import jwt

from common.admission import CACHE_SCOPE
from common.inference_privacy import client_ip_logging_enabled
from common.jwks_verifier import JWKSVerifier, JWKSVerifyError
from inference.client import api_gateway_client
from inference.config import settings
from inference.core.http_client import http_client
from inference.core.orchestrator import OrchestrationService
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.formparsers import MultiPartException, MultiPartParser

from common.exception_handlers import register_exception_handlers
from common.logger import setup_logging
from common.app_setup import setup_cors, add_standard_health_routes
from common.middleware import RequestIDMiddleware

# Configure logging
logger = setup_logging(
    level=settings.log_level,
    service_name="inference-gateway",
    use_json=not settings.is_development,
    logger_name="services.inference",
)

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Inference Gateway - OpenAI Compatible Endpoint",
)

# Register standard exception handlers
register_exception_handlers(app)

setup_cors(app, os.getenv("ALLOWED_ORIGINS", ""), settings.is_development)

# Added last so it runs first: every request, CORS preflights included, gets an id.
app.add_middleware(RequestIDMiddleware)


# Add standard / and /health routes
add_standard_health_routes(
    app=app,
    app_name=settings.app_name,
    app_version=settings.app_version,
    environment=settings.environment,
)


@app.get("/metrics", include_in_schema=False)
async def metrics_endpoint():
    """Prometheus scrape target.

    Unauthenticated because Prometheus has no credential to present. It exposes
    counts and timings only, never prompts or responses, and the port is not
    published outside the cluster.
    """
    # Set as a header rather than media_type: Starlette appends its own
    # charset to a text/* media_type, and CONTENT_TYPE_LATEST already
    # carries one.
    return Response(
        generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST}
    )


@app.on_event("shutdown")
async def shutdown_event():
    from inference.core.handlers.completion import drain_stream_accounting

    await drain_stream_accounting()
    await http_client.close_client()
    await api_gateway_client.close_client()


_sandbox_verifier: Optional[JWKSVerifier] = None


def _get_sandbox_verifier() -> JWKSVerifier:
    """Lazily build the JWKS verifier for external-mode sandbox tokens.

    Mirrors api_gateway.rbac.middleware._get_verifier: generic OIDC IdPs issue
    tokens with aud=client_id, while InferiaAuth issues aud=app_namespace.
    """
    global _sandbox_verifier
    if _sandbox_verifier is None:
        audience = (
            settings.oauth_client_id
            if settings.auth_provider == "oidc"
            else settings.app_namespace
        )
        _sandbox_verifier = JWKSVerifier(
            jwks_url=settings.external_auth_url.rstrip("/") + "/.well-known/jwks.json",
            issuer=settings.external_auth_issuer,
            audience=audience,
            cache_ttl=settings.oauth_jwks_cache_ttl_seconds,
            verify=settings.httpx_verify,
        )
    return _sandbox_verifier


def _sandbox_key_from_claims(claims: dict) -> str:
    """Build the `sandbox:{org_id}:{user_id}` key from verified JWT claims.

    The `sub` of an InferiaAuth token is prefixed (`user:<uuid>`); the prefix
    MUST be stripped because the policy engine splits this key on ':' and
    requires exactly 3 parts. org_id comes from the explicit `org_id` claim,
    else the first entry of `org_ids[]` (matches api_gateway extraction).
    """
    sub = claims.get("sub", "") or ""
    user_id = sub.split(":", 1)[1] if ":" in sub else sub
    org_id = claims.get("org_id")
    if not org_id:
        org_ids = claims.get("org_ids") or []
        org_id = org_ids[0] if org_ids else None
    return f"sandbox:{org_id}:{user_id}"


def extract_api_key(authorization: str, sandbox: bool = False) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid API Key format")
    token = authorization.split(" ")[1]

    if sandbox:
        # External SSO (oidc/inferiaauth): the bearer is an EdDSA JWT issued by
        # the IdP, verified via JWKS — NOT the local HS256 secret. The verifier
        # already enforces type==access + iss/aud/sub/exp/iat.
        if settings.is_external_mode:
            try:
                claims = _get_sandbox_verifier().verify_sync(token)
            except JWKSVerifyError:
                raise HTTPException(
                    status_code=401, detail="Invalid JWT token for sandbox mode"
                )
            return _sandbox_key_from_claims(claims)

        # Local mode: built-in HS256 access token.
        try:
            payload = jwt.decode(
                token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm],
                options={"require": ["exp", "sub", "type"]},
            )
            if payload.get("type") != "access":
                raise HTTPException(
                    status_code=401, detail="Invalid token type for sandbox mode"
                )
            return f"sandbox:{payload.get('org_id')}:{payload.get('sub')}"
        except jwt.PyJWTError:
            raise HTTPException(
                status_code=401, detail="Invalid JWT token for sandbox mode"
            )

    return token


def extract_client_ip(request: Request) -> Optional[str]:
    """The connection's source IP.

    uvicorn already replaces it with X-Forwarded-For when the request came
    through a proxy listed in FORWARDED_ALLOW_IPS. Reading the headers here
    would let any client write whatever IP it likes into the logs.
    """
    if client_ip_logging_enabled() and request.client and request.client.host:
        return request.client.host
    return None


@app.get("/v1/models")
async def list_models(
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    List available models.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    return await OrchestrationService.list_models(api_key, sandbox=is_sandbox)


@app.post("/v1/chat/completions")
async def create_completion(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Main chat completion endpoint.
    Delegates orchestration to OrchestrationService.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    cache_scope = request.headers.get(CACHE_SCOPE)
    if cache_scope is not None and not re.fullmatch("[0-9a-f]{64}", cache_scope):
        raise HTTPException(400, "Invalid cache scope")
    return await OrchestrationService.handle_completion(
        cache_scope=cache_scope,
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/messages")
async def create_message(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    x_api_key: str = Header(None, alias="x-api-key"),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Anthropic Messages API surface.
    Translates in, runs the ordinary completion path, translates out.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    # Anthropic clients send the key as x-api-key rather than a bearer token.
    # Sandbox still goes through extract_api_key, which verifies the JWT in the
    # bearer header; x-api-key must not be a way around that.
    if is_sandbox:
        api_key = extract_api_key(authorization, True)
    else:
        api_key = x_api_key or extract_api_key(authorization, False)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_messages(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/embeddings")
async def create_embeddings(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Embeddings endpoint - OpenAI compatible.
    Supports text embedding models deployed via Infinity or TEI.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_embeddings(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


# Bound the entire envelope, including uploads without a content-length.
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_MEDIA_JSON_BYTES = 24 * 1024 * 1024


class _UploadTooLarge(MultiPartException):
    """Let the multipart parser close any spooled files on overflow."""


async def _limited_stream(request: Request, limit: int):
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError:
        raise HTTPException(400, "Invalid content length") from None
    if declared < 0:
        raise HTTPException(400, "Invalid content length")
    if declared > limit:
        raise _UploadTooLarge("Upload exceeds the request limit")
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _UploadTooLarge("Upload exceeds the request limit")
        yield chunk


async def _media_json(request: Request, limit: int = MAX_MEDIA_JSON_BYTES) -> dict:
    content = bytearray()
    try:
        async for chunk in _limited_stream(request, limit):
            content.extend(chunk)
        body = json.loads(content)
    except _UploadTooLarge:
        raise HTTPException(413, "Request body too large") from None
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid JSON in request body") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    return body


@app.post("/v1/ocr")
async def ocr(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """Read text from one inline PNG or JPEG with a vision chat model."""
    response.headers["Cache-Control"] = "no-store"
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    return await OrchestrationService.handle_ocr(
        api_key=api_key,
        body=await _media_json(request, 12 << 20),
        background_tasks=background_tasks,
        ip_address=extract_client_ip(request),
        sandbox=is_sandbox,
    )


@app.post("/v1/rerank")
async def rerank(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """Rank text documents by relevance to a query. Results use zero-based indices."""
    response.headers["Cache-Control"] = "no-store"
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    return await OrchestrationService.handle_rerank(
        api_key=api_key,
        body=await _media_json(request, 2 << 20),
        background_tasks=background_tasks,
        ip_address=extract_client_ip(request),
        sandbox=is_sandbox,
    )


@app.post("/v1/audio/transcriptions")
async def create_transcription(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """Speech-to-text endpoint - OpenAI compatible (multipart upload)."""
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    if request.headers.get("content-type", "").partition(";")[0].lower() != "multipart/form-data":
        raise HTTPException(400, "Expected a multipart form")
    try:
        form = await MultiPartParser(
            request.headers, _limited_stream(request, MAX_AUDIO_BYTES),
            max_files=1, max_fields=16, max_part_size=64 * 1024,
        ).parse()
    except _UploadTooLarge:
        raise HTTPException(413, "Audio upload too large (max 25 MiB)") from None
    except (MultiPartException, ValueError):
        raise HTTPException(400, "Expected a multipart form") from None

    try:
        upload = form.get("file")
        model = form.get("model")
        if upload is None or isinstance(upload, str) or not isinstance(model, str):
            raise HTTPException(400, "Model and file are required")
        fields = {
            k: v for k, v in form.items() if isinstance(v, str) and k not in ("model", "file")
        }
        audio = await upload.read(MAX_AUDIO_BYTES + 1)
    finally:
        await form.close()

    return await OrchestrationService.handle_transcription(
        api_key=api_key,
        model=model,
        audio=audio,
        filename=upload.filename or "audio",
        content_type=upload.content_type,
        fields=fields,
        background_tasks=background_tasks,
        ip_address=extract_client_ip(request),
        sandbox=is_sandbox,
    )


@app.post("/v1/audio/speech")
async def create_speech(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """Text-to-speech endpoint - OpenAI compatible. Returns audio bytes."""
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request, 64 * 1024)

    return await OrchestrationService.handle_speech(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=extract_client_ip(request),
        sandbox=is_sandbox,
    )


@app.post("/v1/images/generations")
async def create_image(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Generate images with an image deployment.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_image_generation(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/images/edits")
async def create_image_edit(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Image edit endpoint - OpenAI compatible (image-to-image).
    Supports image editing/variation models deployed via InferaDiffusion.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_image_edit(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/images/variations")
async def create_image_variation(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Image variations endpoint - OpenAI compatible.
    Creates variations of the input image.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_image_variations(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/videos/generations")
async def create_video(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Generate video from text and an optional inline reference image.
    Poll a pending job with the returned ID, same API key and model.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_video_generation(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/videos/edits")
async def create_video_edit(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Video edit endpoint - OpenAI compatible.
    Supports video editing models deployed via InferaDiffusion.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_video_edit(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.post("/v1/videos/extensions")
async def create_video_extension(
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Video extension endpoint - OpenAI compatible.
    Supports video extension models deployed via InferaDiffusion.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)
    body = await _media_json(request)
    client_ip = extract_client_ip(request)

    return await OrchestrationService.handle_video_extension(
        api_key=api_key,
        body=body,
        background_tasks=background_tasks,
        ip_address=client_ip,
        sandbox=is_sandbox,
    )


@app.get("/v1/videos/{video_id}")
async def get_video_status(
    video_id: str,
    model: str = Query(..., min_length=1, max_length=256, description="Model used for video generation"),
    authorization: str = Header(None),
    sandbox: str = Header(None, alias="x-sandbox"),
):
    """
    Get video generation status and retrieve completed video.
    Poll this endpoint after initiating video generation.
    """
    is_sandbox = sandbox.lower() == "true" if sandbox else False
    api_key = extract_api_key(authorization, is_sandbox)

    return await OrchestrationService.handle_video_status(
        api_key=api_key,
        video_id=video_id,
        model=model,
        sandbox=is_sandbox,
    )
