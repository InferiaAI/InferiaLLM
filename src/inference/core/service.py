import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException
from inference.client import api_gateway_client
from inference.config import settings
from common.admission import NotDispatched
from common.circuit_breaker import CircuitBreaker, CircuitState, circuit_breaker_registry
from typing import Dict, Any, AsyncGenerator, Optional
import json
import logging
import httpx
from urllib.parse import urlparse
from .http_client import http_client
from .providers import get_adapter
from .concurrency_limiter import upstream_concurrency_limiter
from .validators import (
    check_resolved_host,
    validate_upstream_url,
    sanitize_headers,
    check_response_size,
)

logger = logging.getLogger(__name__)


def _upstream_error(
    sink: Optional[Dict[str, Any]], status_code: int, message: str
) -> bytes:
    """One error frame for the client, and a record of it for the caller.

    An upstream failure cannot be raised past the consumer without ending the
    stream, so it is sent as data. That leaves the caller unable to see it, and
    matching the frame's text would rot the moment someone rewords a message.
    The sink carries it out of band instead.
    """
    if sink is not None:
        sink["status_code"] = status_code
        sink["message"] = message
    return f"data: {json.dumps({'error': message})}\n\n".encode("utf-8")


def _admission_error(sink, rejection: NotDispatched) -> bytes:
    if sink is not None:
        sink["not_dispatched"] = rejection.reason
        sink["retry_after"] = rejection.headers["Retry-After"]
    return _upstream_error(sink, rejection.status_code, rejection.detail)


_OPEN = "Upstream temporarily unavailable (circuit breaker open)"


@asynccontextmanager
async def _admit(key: str, breaker: CircuitBreaker):
    # Reject offline targets early, then recheck after waiting for capacity.
    # A route chosen before the queue can fail while a request waits.
    if breaker.state != CircuitState.CLOSED and not await breaker._can_execute():
        raise NotDispatched("circuit-open", _OPEN)
    async with upstream_concurrency_limiter.limit(key), breaker.permit() as allowed:
        if not allowed:
            raise NotDispatched("circuit-open", _OPEN)
        yield


async def _send(request, breaker: CircuitBreaker) -> httpx.Response:
    """Only connection establishment failures are safe to reroute."""
    try:
        return await request
    except httpx.PoolTimeout:
        raise NotDispatched("pool-timeout", "Gateway connection pool busy") from None
    except (httpx.ConnectError, httpx.ConnectTimeout):
        await breaker._record_failure()
        raise NotDispatched("connect", "Upstream provider is unavailable") from None


class GatewayService:
    @staticmethod
    async def resolve_context(
        api_key: str, model: str, model_type: str = "inference", sandbox: bool = False
    ) -> Dict[str, Any]:
        """Resolves deployment context via Filtration Gateway."""
        context = await api_gateway_client.resolve_context(
            api_key, model, model_type, sandbox
        )

        if not context.get("valid"):
            # A wrong model name must not read as a bad API key.
            status_code = 404 if context.get("reason") == "model_not_found" else 401
            raise HTTPException(
                status_code=status_code, detail=context.get("error", "Unauthorized")
            )

        return context

    @staticmethod
    def _build_full_url(endpoint_url: str, chat_path: str) -> str:
        """
        Build the full URL, handling cases where endpoint already contains part of the path.
        Prevents duplicate paths like /v1/v1/chat/completions
        """
        # Strip trailing slashes from endpoint
        endpoint = endpoint_url.rstrip("/")

        # If endpoint already contains the full path, use it as-is
        if (
            endpoint.endswith("/chat/completions")
            or (chat_path == "/v1/chat" and endpoint.endswith(chat_path))
            or endpoint.endswith("/messages")
            or endpoint.endswith("/embeddings")
            or (chat_path == "/v1/rerank" and endpoint.endswith("/rerank"))
            or endpoint.endswith("/images/generations")
            or endpoint.endswith("/images/edits")
            or endpoint.endswith("/images/variations")
            or endpoint.endswith("/videos/generations")
            or endpoint.endswith("/videos/edits")
            or endpoint.endswith("/videos/extensions")
            or endpoint.endswith("/audio/transcriptions")
            or endpoint.endswith("/audio/speech")
        ):
            return endpoint

        # If endpoint already contains /v1 or /openai (e.g. Groq, Cerebras, Gemini),
        # strip /v1 from the path to avoid duplication
        if endpoint.endswith("/v1") or endpoint.endswith("/openai"):
            if chat_path.startswith("/v1"):
                return endpoint + chat_path[3:]  # Skip the /v1 part
            return endpoint + chat_path

        # If endpoint already contains /generate (for InferaDiffusion video endpoints)
        # Video paths already include /generate, so we need to strip it to avoid duplication
        if endpoint.endswith("/generate"):
            if chat_path.startswith("/generate"):
                return endpoint + chat_path[9:]  # Skip /generate
            return endpoint + chat_path

        # Standard case - just append the path
        return endpoint + chat_path

    @staticmethod
    def _get_allowed_hosts() -> list[str]:
        """Parse allowed internal hosts from config, plus the operator's proxies."""
        raw = settings.upstream_allowed_internal_hosts or ""
        hosts = [h.strip() for h in raw.split(",") if h.strip()]
        # Worker and external traffic go through these when they are set.
        for proxy in (settings.envoy_url, settings.external_proxy_url):
            if isinstance(proxy, str) and urlparse(proxy).hostname:
                hosts.append(urlparse(proxy).hostname)
        return hosts

    @staticmethod
    def resolves_names_for(deployment: Dict) -> bool:
        """Whether *deployment*'s endpoint was typed in by a user.

        Only external deployments have no pool. Worker and k8s endpoints are
        set by the platform and often name a private host it can reach.
        """
        return not deployment.get("pool_id")

    @staticmethod
    async def _checked_url(url: str, resolve_names: bool) -> tuple[str, httpx.AsyncClient]:
        """The URL to request and the client to send it with.

        A user-entered endpoint goes through the guarded client, which checks
        each connection's address as it opens.
        """
        allowed = GatewayService._get_allowed_hosts()
        url = validate_upstream_url(url, allowed)
        if not resolve_names:
            return url, http_client.get_client()
        await check_resolved_host(url, allowed)
        return url, http_client.get_client(guarded=True)

    @staticmethod
    async def stream_upstream(
        endpoint_url: str,
        payload: Dict,
        headers: Dict,
        engine: str = "vllm",
        concurrency_key: str = "default",
        error_sink: Optional[Dict[str, Any]] = None,
        resolve_names: bool = True,
        breaker: CircuitBreaker | None = None,
    ) -> AsyncGenerator[bytes, None]:
        adapter = get_adapter(engine)
        chat_path = adapter.get_chat_path()
        transformed_payload = adapter.transform_request(payload)
        full_url = GatewayService._build_full_url(endpoint_url, chat_path)

        # Validate URL and headers before making upstream request
        try:
            full_url, client = await GatewayService._checked_url(full_url, resolve_names)
            headers = sanitize_headers(headers)
        except ValueError as e:
            logger.error(f"Upstream validation failed: {e}")
            yield _upstream_error(error_sink, 500, "Invalid upstream configuration")
            return

        breaker = breaker or circuit_breaker_registry.get_or_create(
            f"upstream:{concurrency_key}",
            failure_threshold=5,
            recovery_timeout=30.0,
            expected_exception=(httpx.HTTPStatusError, httpx.RequestError),
        )

        max_bytes = settings.upstream_max_response_bytes
        try:
            # A live token stream consumes GPU capacity until its body ends.
            # Also count it during decoding for the autoscaler's load gauges.
            async with _admit(concurrency_key, breaker):
                request = client.build_request(
                    "POST", full_url, json=transformed_payload, headers=headers
                )
                response = await _send(client.send(request, stream=True), breaker)
                response.raise_for_status()
                try:
                    total_bytes = 0
                    async for chunk in response.aiter_raw():
                        total_bytes += len(chunk)
                        if total_bytes > max_bytes:
                            yield _upstream_error(
                                error_sink, 502, "Upstream response exceeded size limit"
                            )
                            return
                        yield chunk
                    await breaker._record_success()
                finally:
                    await response.aclose()
        except NotDispatched as exc:
            yield _admission_error(error_sink, exc)
        except HTTPException as e:
            # Local admission failure, independent of the selected worker.
            yield _upstream_error(error_sink, e.status_code, "Upstream capacity unavailable")
        except httpx.HTTPStatusError as e:
            # A 4xx is about this request, not the upstream's health.
            if e.response.status_code >= 500:
                await breaker._record_failure()
            # Some providers echo prompts and inline files in error responses.
            await e.response.aclose()
            logger.error("Streaming provider returned HTTP %s", e.response.status_code)
            yield _upstream_error(
                error_sink, 502, "Upstream provider returned an error"
            )
        except Exception as e:
            await breaker._record_failure()
            logger.error("Streaming provider failed (%s)", type(e).__name__)
            yield _upstream_error(error_sink, 502, "Streaming connection failed")

    @staticmethod
    async def call_upstream_raw(
        endpoint_url: str,
        path: str,
        headers: Dict,
        *,
        json_body: Optional[Dict] = None,
        files: Optional[Dict] = None,
        data: Optional[Dict] = None,
        concurrency_key: str = "default",
        resolve_names: bool = True,
        method: str = "POST",
        timeout: float | None = None,
        max_response_bytes: int | None = None,
    ) -> httpx.Response:
        """Read a bounded media response, including multipart and binary jobs."""
        full_url = GatewayService._build_full_url(endpoint_url, path)
        try:
            full_url, client = await GatewayService._checked_url(full_url, resolve_names)
            headers = sanitize_headers(headers)
        except ValueError:
            raise HTTPException(502, "Invalid upstream configuration") from None
        if files:
            # httpx sets the multipart boundary itself.
            headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}

        breaker = circuit_breaker_registry.get_or_create(
            f"upstream:{concurrency_key}",
            failure_threshold=5,
            recovery_timeout=30.0,
            expected_exception=(httpx.HTTPStatusError, httpx.RequestError),
        )
        # Media is already compressed. Avoid unbounded decompression before
        # the body limit is checked, including on responses with no length.
        headers["Accept-Encoding"] = "identity"
        max_bytes = settings.upstream_max_response_bytes
        if max_response_bytes is not None:
            max_bytes = min(max_bytes, max_response_bytes)
        deadline = timeout or settings.upstream_http_timeout_seconds
        try:
            async with _admit(concurrency_key, breaker), asyncio.timeout(deadline):
                async with client.stream(
                    method, full_url,
                    json=json_body,
                    files=files,
                    data=data,
                    headers=headers,
                    follow_redirects=False,
                    timeout=deadline,
                ) as resp:
                    resp.raise_for_status()
                    if resp.headers.get("content-encoding", "identity").lower() != "identity":
                        raise HTTPException(502, "Unsupported upstream content encoding")
                    if int(resp.headers.get("content-length", 0)) > max_bytes:
                        raise HTTPException(502, "Upstream response exceeded size limit")
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        if len(body) + len(chunk) > max_bytes:
                            raise HTTPException(502, "Upstream response exceeded size limit")
                        body.extend(chunk)
            await breaker._record_success()
            return httpx.Response(
                resp.status_code, content=bytes(body),
                headers={"Content-Type": resp.headers.get("content-type", "")},
            )
        except HTTPException:
            raise
        except (TimeoutError, httpx.TimeoutException):
            await breaker._record_failure()
            raise HTTPException(504, "Media provider timed out") from None
        except httpx.HTTPStatusError as e:
            # A 4xx is about this request, not the upstream's health.
            status = e.response.status_code
            if status >= 500:
                await breaker._record_failure()
            retry = e.response.headers.get("retry-after", "")
            headers = {}
            if status in (429, 503) and retry.isascii() and retry.isdigit() and len(retry) <= 5:
                headers["Retry-After"] = retry
            raise HTTPException(
                status_code=status if e.response.is_client_error or status in (503, 504) else 502,
                detail="Upstream provider returned an error",
                headers=headers,
            ) from None
        except Exception as e:
            await breaker._record_failure()
            logger.warning("Media request failed (%s)", type(e).__name__)
            raise HTTPException(
                status_code=502, detail="Upstream provider is unavailable"
            ) from None

    @staticmethod
    async def call_upstream(
        endpoint_url: str,
        payload: Dict,
        headers: Dict,
        engine: str = "vllm",
        path: str = None,
        concurrency_key: str = "default",
        timeout: float = None,
        transform_response: bool = True,
        resolve_names: bool = True,
        breaker: CircuitBreaker | None = None,
    ) -> Dict:
        adapter = get_adapter(engine)
        # Use custom path if provided, otherwise use adapter's chat path
        if path:
            full_url = GatewayService._build_full_url(endpoint_url, path)
        else:
            chat_path = adapter.get_chat_path()
            full_url = GatewayService._build_full_url(endpoint_url, chat_path)

        # Validate URL and headers before making upstream request
        try:
            full_url, client = await GatewayService._checked_url(full_url, resolve_names)
            headers = sanitize_headers(headers)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        transformed_payload = adapter.transform_request(payload)
        max_bytes = settings.upstream_max_response_bytes

        breaker = breaker or circuit_breaker_registry.get_or_create(
            f"upstream:{concurrency_key}",
            failure_threshold=5,
            recovery_timeout=30.0,
            expected_exception=(httpx.HTTPStatusError, httpx.RequestError),
        )

        # The shared client already has a shorter connection deadline.
        request_timeout = httpx.USE_CLIENT_DEFAULT
        if timeout is not None:
            request_timeout = httpx.Timeout(
                timeout, connect=min(settings.upstream_http_connect_timeout_seconds, timeout),
            )
        try:
            async with _admit(concurrency_key, breaker):
                resp = await _send(
                    client.post(full_url, json=transformed_payload, headers=headers, timeout=request_timeout),
                    breaker,
                )
                resp.raise_for_status()

                # Check response size before parsing
                content_length = resp.headers.get("content-length")
                if content_length:
                    check_response_size(int(content_length), max_bytes)
                body = resp.content
                if len(body) > max_bytes:
                    raise HTTPException(
                        status_code=502,
                        detail="Upstream response exceeded size limit",
                    )
                raw_response = resp.json()

                await breaker._record_success()
                if transform_response:
                    return adapter.transform_response(raw_response)
                return raw_response
        except HTTPException:
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                await breaker._record_failure()
            logger.error("Provider returned HTTP %s", e.response.status_code)
            raise HTTPException(
                status_code=e.response.status_code,
                detail="Upstream provider returned an error",
            )
        except Exception as e:
            await breaker._record_failure()
            logger.error("Provider request failed (%s)", type(e).__name__)
            raise HTTPException(
                status_code=502, detail="Upstream provider is unavailable"
            )
