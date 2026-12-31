"""Client addresses cross inference analytics boundaries only with explicit opt-in."""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from inference.app import extract_client_ip
from inference.client import ApiGatewayClient
from inference.core import request_logger


ADDRESS = "203.0.113.4"


@pytest.mark.parametrize("setting", [None, "", "false", "1", "yes", "true"])
def test_client_ip_requires_explicit_opt_in(monkeypatch, setting):
    monkeypatch.delenv("INFERIA_LOG_CLIENT_IPS", raising=False)
    if setting is not None:
        monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", setting)
    request = Request({
        "type": "http", "client": (ADDRESS, 8443),
        "headers": [(b"x-forwarded-for", b"192.0.2.9")],
    })
    assert extract_client_ip(request) == (ADDRESS if setting == "true" else None)
    assert request.client.host == ADDRESS


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_request_logger_keeps_usage_independent(monkeypatch, enabled):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", str(enabled).lower())
    gateway = AsyncMock()
    monkeypatch.setattr(request_logger, "api_gateway_client", gateway)
    await request_logger.RequestLogger.log(
        deployment_id="dep", user_id="api", model="m", request_payload={},
        start_time=time.time(), request_type="llm", applied_policies=[],
        log_payloads=True, ip_address=ADDRESS, prompt_tokens=3, completion_tokens=5,
    )
    assert gateway.log_inference.await_args.kwargs["ip_address"] == (ADDRESS if enabled else None)
    assert gateway.track_usage.await_args.args[2]["total_tokens"] == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("unified", [False, True])
async def test_transport_protects_even_direct_calls(monkeypatch, enabled, unified):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", str(enabled).lower())
    client = ApiGatewayClient()
    transport = AsyncMock()
    monkeypatch.setattr(client, "_get_client", lambda: transport)
    if unified:
        client.accounting = transport
    try:
        await client.log_inference("dep", "api", "m", ip_address=ADDRESS)
        await asyncio.gather(*client._pending_logs)
        record = (transport.log_inference.await_args.args[0] if unified
                  else transport.post.await_args.kwargs["json"])
        assert record["ip_address"] == (ADDRESS if enabled else None)
    finally:
        await client.close_client()
