"""What the gateway proxy may and may not forward to orchestration.

The proxy attaches the internal API key and the caller's identity headers, so
a request must not be able to leave its route's prefix or choose its own org.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from api_gateway.gateway import proxy_routes


@pytest.fixture
def upstream():
    """A proxy client that records each request instead of sending it."""
    client = MagicMock()
    client.request = AsyncMock(
        return_value=httpx.Response(200, json={}, headers={"content-type": "application/json"})
    )
    with patch.object(
        proxy_routes.gateway_http_client, "get_proxy_client", return_value=client
    ):
        yield client


def _sent(upstream):
    kwargs = upstream.request.call_args.kwargs
    return kwargs["url"], {k.lower(): v for k, v in kwargs["headers"].items()}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/v1/workers/%2e%2e/%2e%2e/deployment/deletepool/p1",
    "/v1/workers/%2e/register",
])
async def test_unauthenticated_routes_reject_dot_segments(client, upstream, path):
    r = await client.post(path) if "workers" in path else await client.get(path)

    assert r.status_code == 400
    upstream.request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/v1/providers/%2e%2e/%2e%2e/%2e%2e/v1/admin/workers/x",
    "/v1/deployment/%2e%2e/v1/models/import",
    "/v1/nodes/%2e%2e/%2e%2e/deployment/deletepool/p1",
])
async def test_authenticated_routes_reject_dot_segments(client, upstream, admin_token, path):
    r = await client.request(
        "GET" if "providers" in path else "POST", path,
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert r.status_code == 400
    upstream.request.assert_not_called()


@pytest.mark.asyncio
async def test_caller_cannot_choose_the_forwarded_org(client, upstream, admin_token):
    await client.get(
        "/v1/deployments/list",
        headers={
            "Authorization": f"Bearer {admin_token}",
            "X-Organization-ID": "someone-elses-org",
            "X-User-ID": "someone-else",
            "X-Internal-API-Key": "guess",
        },
    )

    _, headers = _sent(upstream)
    assert headers["x-organization-id"] == "org_default"
    assert headers["x-user-id"] == "user_admin_001"
    assert headers["x-internal-api-key"] == proxy_routes.settings.internal_api_key
    # One value each: orchestration reads the first of a repeated header.
    names = [k.lower() for k in upstream.request.call_args.kwargs["headers"]]
    assert names.count("x-organization-id") == 1
    assert "authorization" not in headers


@pytest.mark.asyncio
async def test_worker_passthrough_keeps_only_the_worker_token(client, upstream):
    await client.post(
        "/v1/workers/register",
        json={},
        headers={
            "Authorization": "Bearer bootstrap-jwt",
            "X-Organization-ID": "someone-elses-org",
            "X-User-ID": "someone-else",
        },
    )

    url, headers = _sent(upstream)
    assert url.endswith("/v1/workers/register")
    assert headers["authorization"] == "Bearer bootstrap-jwt"
    assert "x-organization-id" not in headers
    assert "x-user-id" not in headers


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/v1", "/v1/deployment"])
async def test_provider_discovery_uses_the_deployment_router(prefix, client, upstream, admin_token):
    result = await client.get(
        prefix + "/provider/resources?provider=managed",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert result.status_code == 200
    url, _ = _sent(upstream)
    assert httpx.URL(url).path == "/deployment/provider/resources"
    assert upstream.request.call_args.kwargs["params"]["provider"] == "managed"


@pytest.mark.asyncio
async def test_only_the_provider_list_is_proxied_from_inventory(client, upstream, admin_token):
    auth = {"Authorization": f"Bearer {admin_token}"}

    ok = await client.get("/v1/inventory/providers", headers=auth)
    heartbeat = await client.post("/v1/inventory/heartbeat", json={}, headers=auth)
    nodes = await client.get("/v1/inventory/nodes/nosana", headers=auth)

    assert ok.status_code == 200
    assert heartbeat.status_code in (404, 405)
    assert nodes.status_code in (404, 405)
    assert upstream.request.call_count == 1


@pytest.mark.parametrize("node_id", ["..", "n1", "x%3Fshell=1", "x%23"])
def test_the_worker_websocket_needs_a_node_uuid(node_id, monkeypatch):
    """The node id goes into the upstream URL, so ? and # must not reach it."""
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    from api_gateway.app import app

    from api_gateway.models import UserContext

    async def _logged_in(_token):
        return UserContext(user_id="u1", username="a@b.com", email="a@b.com",
                           roles=["admin"], permissions=["admin:all"], org_id="org1",
                           quota_limit=1, quota_used=0)

    connected = []
    monkeypatch.setattr(proxy_routes, "_get_ws_user_context", _logged_in)
    monkeypatch.setattr(proxy_routes.authz_service, "require_permission", lambda *a: None)
    monkeypatch.setattr(proxy_routes, "websockets",
                        SimpleNamespace(connect=lambda *a, **k: connected.append(a)))
    with pytest.raises(WebSocketDisconnect):
        with TestClient(app).websocket_connect(
            f"/v1/admin/workers/{node_id}/logs", subprotocols=["inferia.v1", "bearer.t"],
        ):
            pass
    assert connected == []
