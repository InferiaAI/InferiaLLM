from uuid import uuid4

import httpx
import pytest
import respx
from inferia_managed_endpoints import Endpoint, ManagedEndpoint


@pytest.mark.parametrize("origin", [
    "http://external", "http://localhost", "https://name:pw@internal",
    "https://internal/v1", "file:///etc", "https://internal?query",
])
def test_rejects_invalid_origins(origin):
    with pytest.raises(ValueError):
        Endpoint(origin=origin, model="m", organization="tenant")


@pytest.mark.asyncio
async def test_operator_controls_target_and_model(tmp_path, monkeypatch):
    path = tmp_path / "targets.yaml"
    path.write_text("version: 1\nendpoints:\n  rack: {origin: 'https://inference', model: m, organization: a}")
    monkeypatch.setenv("INFERIA_ENDPOINTS_FILE", str(path))
    adapter = ManagedEndpoint()
    spec = dict(deployment_id=str(uuid4()), engine="vllm", model_id="m", organization_id="a")
    for change in ({"model_id": "n"}, {"organization_id": "b"}, {"engine": "wrong"}):
        with pytest.raises(ValueError):
            await adapter.provision_node(pool_id="rack", provider_resource_id="gpu", metadata={**spec, **change})
    binding = await adapter.provision_node(pool_id="rack", provider_resource_id="gpu", metadata=spec)
    with respx.mock() as server:
        route = server.get("https://inference/v1/models")
        route.mock(return_value=httpx.Response(200, json={"data":[{"id":"n"}]}))
        with pytest.raises(RuntimeError):
            await adapter.wait_for_ready(**binding)
        route.mock(return_value=httpx.Response(200, json={"data":[{"id":"m"}]}))
        assert await adapter.wait_for_ready(**binding) == "https://inference"
        await adapter.deprovision_node(**binding)
        assert len(server.calls) == 2
