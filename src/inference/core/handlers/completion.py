"""Chat completion request handler (streaming + standard)."""

import asyncio
import logging
import time
from contextlib import aclosing, nullcontext
from typing import Dict, Optional, Set

from anyio import move_on_after
from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from starlette.datastructures import Headers, MutableHeaders

from common import extensions
from common.admission import CHECK_ADMISSION, NOT_DISPATCHED
from common.http_client import request_id_ctx
from inference.client import api_gateway_client
from inference.config import settings
from ..providers import is_external_engine, resolve_upstream
from ..worker_routing import (
    echo_requested_model,
    envoy_route_headers,
    provider_auth,
    upstream_model,
)
from ..rate_limiter import rate_limiter
from ..replica_routing import replica_router
from ..request_logger import RequestLogger
from ..service import GatewayService
from ..stream_processor import StreamProcessor
from .chat_media import checked_chat

logger = logging.getLogger(__name__)

# Retain unfinished stream accounting tasks through shutdown.
_background_log_tasks: Set[asyncio.Task] = set()


async def drain_stream_accounting():
    if _background_log_tasks:
        await asyncio.gather(*tuple(_background_log_tasks), return_exceptions=True)


class _CompletionStream(StreamingResponse):
    def __init__(self, *args, failure, **kwargs):
        super().__init__(*args, **kwargs)
        self.failure = failure

    async def __call__(self, scope, receive, send):
        # Admission runs inside the generator. Wait for its first frame before
        # committing HTTP 200, even for callers without the hosted backup path.
        # Only a local rejection can mark a request as safe to reroute.
        start = None

        async def relay(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                return
            if start is not None:
                # Report failures before the first frame without enabling
                # replay of a POST that may already have reached an engine.
                if "status_code" in self.failure:
                    start["status"] = self.failure["status_code"]
                if reason := self.failure.get("not_dispatched"):
                    headers = MutableHeaders(scope=start)
                    headers["Retry-After"] = self.failure["retry_after"]
                    if Headers(scope=scope).get(CHECK_ADMISSION) == "1":
                        headers[NOT_DISPATCHED] = reason
                await send(start)
                start = None
            await send(message)

        return await super().__call__(scope, receive, relay)

    async def stream_response(self, send):
        try:
            await super().stream_response(send)
        finally:
            # The client can disconnect during ASGI send, while both the
            # worker and admission lease are suspended at a generator yield.
            with move_on_after(2, shield=True):
                await self.body_iterator.aclose()


class CompletionHandler:
    @staticmethod
    async def handle(
        api_key: str,
        body: Dict,
        background_tasks: BackgroundTasks,
        ip_address: Optional[str] = None,
        sandbox: bool = False,
        cache_scope: str | None = None,
    ):
        start_time = time.time()
        applied_policies = []

        # Validation
        model = body.get("model")
        messages = body.get("messages", [])
        if (
            not isinstance(model, str)
            or not model.strip()
            or not isinstance(messages, list)
            or not messages
        ):
            raise HTTPException(
                status_code=400, detail="Model and messages are required"
            )

        # 1. Resolve Context
        context = await GatewayService.resolve_context(api_key, model, sandbox=sandbox)

        deployment = context["deployment"]
        deployment_id = deployment.get("id")
        concurrency_key = str(deployment_id or model)
        user_context_id = context["user_id_context"]
        org_id = context.get("org_id")
        rate_limit_config = context.get("rate_limit_config")
        log_payloads = context.get("log_payloads") is True

        # 2. Rate Limit
        if rate_limit_config and rate_limit_config.get("enabled", True):
            applied_policies.append("rate_limit")
            rpm = int(rate_limit_config.get("rpm", 0))
            if rpm > 0:
                allowed, wait_time = rate_limiter.check_limit(
                    f"deployment:{deployment_id}", rpm
                )
                if not allowed:
                    headers = {"Retry-After": str(int(wait_time) + 1)}
                    raise HTTPException(
                        status_code=429,
                        detail=f"Rate limit exceeded. Limit: {rpm} RPM.",
                        headers=headers,
                    )

        # 3. Check Quota
        applied_policies.append("quota")
        await api_gateway_client.check_quota(user_context_id, model)

        # Only the engine receives attachment bytes. Extensions and accounting
        # see the content types and any text that accompanied them.
        safe_body = await checked_chat(body, deployment.get("engine", "vllm"))

        # 3b. Installed extensions; one may refuse with an HTTPException.
        # /v1/messages comes through here too, already in this format.
        await extensions.before_request(
            request_id=request_id_ctx.get() or "",
            user_id=user_context_id,
            org_id=org_id,
            deployment_id=str(deployment_id) if deployment_id else None,
            model=model,
            request_type="llm",
            body=safe_body,
        )

        # 4. Prepare Provider Request
        endpoint_url = deployment.get("endpoint")
        if not endpoint_url:
            raise HTTPException(
                status_code=500,
                detail="Deployment misconfiguration: No endpoint_url provided",
            )
        endpoint_url = endpoint_url.strip()

        engine = deployment.get("engine", "vllm")
        proxy_url = None if deployment.get("inference_token") else settings.external_proxy_url
        adapter, endpoint_url = resolve_upstream(
            engine, endpoint_url, proxy_url,
        )
        # GatewayService transforms the wire payload using this engine.
        # External proxies speak OpenAI even for native provider adapters.
        if proxy_url and is_external_engine(engine):
            engine = "openai"

        # Resolve upstream auth + routing. Worker-hosted deploys (a pool
        # inference_token is present in the resolved context) auth to the
        # worker's :8080 proxy with that token and must carry the
        # X-Inferia-Deployment-Id header so the worker routes to the right
        # model container; external providers keep their own api_key.
        provider_key, extra_headers = provider_auth(deployment, engine)
        provider_headers = adapter.get_headers(provider_key)
        provider_headers.update(extra_headers)

        # --- Envoy proxy routing ---
        # When ENVOY_URL is configured and the deployment is worker-hosted,
        # route through the front Envoy instead of directly to the worker.
        # The X-Inferia-Route-Cluster header tells Envoy which upstream
        # cluster to forward to (grouped by pool_id or individual node).
        _envoy_url, _envoy_headers = envoy_route_headers(
            deployment, settings.envoy_url,
        )
        if _envoy_url:
            endpoint_url = _envoy_url
            provider_headers.update(_envoy_headers)

        provider_payload = body.copy()
        provider_payload["messages"] = messages

        # Send the real upstream model id (e.g. the ollama tag gemma3:4b),
        # never the human display name the sandbox sent.
        resolved_model = upstream_model(deployment)
        if resolved_model:
            provider_payload["model"] = resolved_model

        # vLLM accepts an account-specific salt even without worker affinity.
        # Other engine types may not support it. Keep it out of logs and extensions.
        if cache_scope and engine == "vllm":
            provider_payload["cache_salt"] = cache_scope
        worker = None
        selection = await replica_router.route(
            deployment, org_id, provider_payload, provider_headers, _envoy_url,
            cache_scope=cache_scope,
        )
        if selection:
            endpoint_url, worker = selection

        # 7. Execute Request
        if body.get("stream"):
            return CompletionHandler._handle_streaming(
                endpoint_url,
                provider_payload,
                provider_headers,
                engine,
                adapter,
                deployment_id,
                user_context_id,
                model,
                safe_body,
                start_time,
                background_tasks,
                applied_policies,
                log_payloads,
                ip_address,
                concurrency_key,
                org_id=org_id,
                resolve_names=GatewayService.resolves_names_for(deployment),
                worker=worker,
            )
        else:
            return await CompletionHandler._handle_standard(
                endpoint_url,
                provider_payload,
                provider_headers,
                engine,
                deployment_id,
                user_context_id,
                model,
                safe_body,
                start_time,
                background_tasks,
                applied_policies,
                log_payloads,
                ip_address,
                concurrency_key,
                org_id=org_id,
                resolve_names=GatewayService.resolves_names_for(deployment),
                worker=worker,
            )

    @staticmethod
    def _handle_streaming(
        endpoint_url,
        provider_payload,
        provider_headers,
        engine,
        adapter,
        deployment_id,
        user_context_id,
        model,
        original_body,
        start_time,
        background_tasks,
        applied_policies,
        log_payloads,
        ip_address,
        concurrency_key,
        org_id=None,
        resolve_names=True,
        worker=None,
    ):
        tokenizer_model = provider_payload.get("model") or model
        tracker = {
            "prompt_tokens": None,
            "completion_tokens": 0,
            "ttft_ms": None,
            "_tokenizer_model": tokenizer_model,
        }

        # Without this the counts are an estimate over the message text, which
        # misses the chat template. Quota reads these numbers.
        options = provider_payload.get("stream_options")
        client_wants_usage = isinstance(options, dict) and options.get("include_usage") is True
        if provider_payload.get("stream") and not options:
            provider_payload["stream_options"] = {"include_usage": True}

        upstream_error: Dict = {}
        stream_gen = GatewayService.stream_upstream(
            endpoint_url,
            provider_payload,
            provider_headers,
            engine,
            concurrency_key=concurrency_key,
            error_sink=upstream_error,
            resolve_names=resolve_names,
            breaker=worker.breaker if worker else None,
        )

        processed_stream = StreamProcessor.process_stream(
            stream_gen,
            start_time,
            tracker,
            rewrite_model=model,
            adapter=adapter,
            drop_usage_chunk=not client_wants_usage,
            error_sink=upstream_error,
        )

        async def logging_generator_wrapper():
            status_code = 200
            error_message = None
            try:
                # Count the selected worker until the stream closes.
                with worker.track() if worker else nullcontext():
                    async with aclosing(stream_gen), aclosing(processed_stream):
                        async for chunk in processed_stream:
                            yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                status_code = 499
                error_message = "Client disconnected"
                raise
            except HTTPException as e:
                status_code = e.status_code
                error_message = str(e.detail) if hasattr(e, "detail") else str(e)
                raise
            except Exception as e:
                status_code = 500
                error_message = str(e)
                raise
            finally:
                # An upstream failure never raises, so nothing above sees it.
                if status_code == 200 and upstream_error:
                    status_code = upstream_error.get("status_code", 502)
                    error_message = upstream_error.get("message")
                # Prefer the engine's usage. Only tokenize text if necessary.
                # A client can leave the queue before the engine sees any work.
                prompt_tokens = tracker["prompt_tokens"]
                if prompt_tokens is None and (status_code == 200 or tracker["completion_tokens"]):
                    prompt_tokens = StreamProcessor.estimate_prompt_tokens(
                        original_body.get("messages", []), tokenizer_model,
                    )
                try:
                    task = asyncio.create_task(
                        RequestLogger.log(
                            deployment_id=deployment_id,
                            user_id=user_context_id,
                            org_id=org_id,
                            model=model,
                            request_payload=original_body,
                            start_time=start_time,
                            request_type="llm",
                            applied_policies=applied_policies,
                            log_payloads=log_payloads and status_code == 200,
                            ip_address=ip_address,
                            status_code=status_code,
                            error_message=error_message,
                            prompt_tokens=prompt_tokens or 0,
                            completion_tokens=tracker["completion_tokens"],
                            ttft_ms=tracker["ttft_ms"],
                            is_streaming=True,
                        )
                    )
                    # Hold a strong reference so the task isn't GC'd before completion
                    _background_log_tasks.add(task)
                    task.add_done_callback(_background_log_tasks.discard)
                    if len(_background_log_tasks) >= settings.gateway_http_max_connections:
                        with move_on_after(5, shield=True):
                            await asyncio.shield(task)
                except RuntimeError:
                    logger.error(
                        "Failed to schedule streaming log task: no running event loop"
                    )

        return _CompletionStream(
            logging_generator_wrapper(),
            failure=upstream_error,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @staticmethod
    async def _handle_standard(
        endpoint_url,
        provider_payload,
        provider_headers,
        engine,
        deployment_id,
        user_context_id,
        model,
        original_body,
        start_time,
        background_tasks,
        applied_policies,
        log_payloads,
        ip_address,
        concurrency_key,
        org_id=None,
        resolve_names=True,
        worker=None,
    ):
        status_code = 200
        prompt_tokens = 0
        completion_tokens = 0

        try:
            with worker.track() if worker else nullcontext():
                response_data = await GatewayService.call_upstream(
                    endpoint_url,
                    provider_payload,
                    provider_headers,
                    engine,
                    concurrency_key=concurrency_key,
                    resolve_names=resolve_names,
                    breaker=worker.breaker if worker else None,
                )

            usage = response_data.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)

            return echo_requested_model(response_data, model)
        except HTTPException as e:
            status_code = e.status_code
            raise
        except Exception:
            status_code = 500
            raise
        finally:
            await RequestLogger.log_response(
                background_tasks,
                deployment_id=deployment_id,
                user_id=user_context_id,
                org_id=org_id,
                model=model,
                request_payload=original_body,
                start_time=start_time,
                request_type="llm",
                applied_policies=applied_policies,
                log_payloads=log_payloads,
                ip_address=ip_address,
                status_code=status_code,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                is_streaming=False,
            )
