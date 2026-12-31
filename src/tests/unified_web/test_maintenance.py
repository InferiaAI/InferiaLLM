"""Exercise the ASGI admission gate without running a server or a database."""

import asyncio
import importlib
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
import httpx
import pytest

from common.middleware import create_internal_auth_middleware
from unified_web.maintenance import MaintenanceGate

web = importlib.import_module("unified_web.app")


@pytest.fixture
def marker(tmp_path, monkeypatch):
    path = tmp_path / "maintenance"
    monkeypatch.setenv("INFERIA_MAINTENANCE_FILE", str(path))
    return path


def client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def test_disabled_by_default_and_invalid_paths_fail_at_startup(monkeypatch, tmp_path):
    monkeypatch.delenv("INFERIA_MAINTENANCE_FILE", raising=False)
    app = web.build_unified_app()
    assert all(item.cls is not MaintenanceGate for item in app.user_middleware)
    for invalid in ("maintenance", str(tmp_path / "missing" / "marker")):
        monkeypatch.setenv("INFERIA_MAINTENANCE_FILE", invalid)
        with pytest.raises(ValueError, match="INFERIA_MAINTENANCE_FILE"):
            web.build_unified_app()


@pytest.mark.asyncio
async def test_drain_rejects_new_work_and_resumes_without_restart(marker, monkeypatch):
    ready = AsyncMock(return_value=True)
    monkeypatch.setattr(web, "_check_ready", ready)
    async with client_for(web.build_unified_app()) as client:
        assert (await client.get("/readyz")).status_code == 200
        marker.write_text("private operator notes")
        for path in ("/livez", "/api/health", "/inf/health", "/inf/metrics"):
            assert (await client.get(path)).status_code == 200
        probe = await client.get("/readyz")
        assert probe.status_code == 503 and not probe.content
        probe = await client.get("/servingz")
        assert probe.status_code == 503 and not probe.content
        assert ready.await_count == 1
        for method, path in (
            ("GET", "/"),
            ("GET", "/v2/models/blobs/id"),
            ("POST", "/api/auth/login"),
            ("POST", "/api/hosted/v1/chat/completions"),
            ("POST", "/inf/v1/chat/completions"),
            ("POST", "/api/internal/completions"),
            ("POST", "/api/internal/logs/create/extra"),
            ("GET", "/api/internal/policy/track_usage"),
            ("POST", "/livez"),
        ):
            result = await client.request(
                method, path, headers={"X-Internal-API-Key": "untrusted"}
            )
            assert result.status_code == 503
            assert result.headers["retry-after"] == "30"
            assert result.headers["cache-control"] == "no-store"
            assert str(marker) not in result.text
            assert marker.read_text() == "private operator notes"
        marker.unlink()
        assert (await client.get("/readyz")).status_code == 200
        assert ready.await_count == 2


@pytest.mark.asyncio
async def test_started_stream_finishes_while_new_requests_are_rejected(
    marker, monkeypatch
):
    started = asyncio.Event()
    finish = asyncio.Event()
    inference = FastAPI()

    @inference.post("/v1/chat/completions")
    async def serve():
        async def body():
            yield b"data: first\n\n"
            started.set()
            await finish.wait()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(web, "inference_app", inference)
    async with client_for(web.build_unified_app()) as client:
        path = "/inf/v1/chat/completions"
        stream = asyncio.create_task(client.post(path))
        try:
            await asyncio.wait_for(started.wait(), 2)
            marker.touch()
            rejected = await asyncio.wait_for(client.post(path), 2)
            assert rejected.status_code == 503
            assert not stream.done()
        finally:
            finish.set()
            response = await asyncio.wait_for(stream, 2)
        assert response.status_code == 200
        assert response.content == b"data: first\n\ndata: [DONE]\n\n"


@pytest.mark.asyncio
async def test_accounting_callbacks_keep_gateway_authentication(marker, monkeypatch):
    gateway = FastAPI()
    gateway.middleware("http")(
        create_internal_auth_middleware(
            internal_api_key="callback-key", check_path_prefix="/internal/"
        )
    )

    @gateway.post("/internal/policy/track_usage")
    @gateway.post("/internal/logs/create")
    async def record():
        return {"recorded": True}

    monkeypatch.setattr(web, "gateway_app", gateway)
    marker.touch()
    async with client_for(web.build_unified_app()) as client:
        for path in ("/api/internal/policy/track_usage", "/api/internal/logs/create"):
            assert (await client.post(path)).status_code == 401
            result = await client.post(
                path, headers={"X-Internal-API-Key": "callback-key"}
            )
            assert result.status_code == 200
            assert result.json() == {"recorded": True}


@pytest.mark.asyncio
async def test_new_websocket_is_declined_before_handshake(marker):
    marker.touch()
    app = web.build_unified_app()
    send = AsyncMock()
    await app(
        {"type": "websocket", "path": "/api/v1/workers/channel", "headers": []},
        AsyncMock(),
        send,
    )
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1013})


@pytest.mark.asyncio
async def test_gate_preserves_asgi_lifespan_and_mounted_probe_path(marker):
    marker.touch()
    inner = AsyncMock()
    gate = MaintenanceGate(inner, str(marker))
    await gate({"type": "lifespan"}, AsyncMock(), AsyncMock())
    await gate(
        {"type": "http", "method": "GET", "path": "/root/livez", "root_path": "/root"},
        AsyncMock(),
        AsyncMock(),
    )
    assert inner.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", ["database", "redis", "controller", None])
async def test_serving_requires_accounting_but_tolerates_a_controller_restart(
    offline, monkeypatch
):
    from types import SimpleNamespace

    for dependency, method in (
        ("database", "check_database"),
        ("redis", "check_redis"),
        ("controller", "check_service"),
    ):
        mock = AsyncMock(
            return_value=SimpleNamespace(
                status="offline" if dependency == offline else "online"
            )
        )
        monkeypatch.setattr(web.health_routes, method, mock)
    async with client_for(web.build_unified_app()) as client:
        probe = await client.get("/servingz")
        assert probe.status_code == (503 if offline in ("database", "redis") else 200)
        assert not probe.content and probe.headers["cache-control"] == "no-store"
        web.health_routes.check_service.assert_not_awaited()
        assert (await client.get("/readyz")).status_code == (503 if offline else 200)
