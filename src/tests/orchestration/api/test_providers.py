"""Tests for the providers HTTP endpoints."""
from __future__ import annotations

from fastapi import FastAPI

from fastapi.testclient import TestClient

from orchestration.api.providers import router  # noqa: E402


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def test_aws_instance_catalog_endpoint_returns_three_classes():
    client = TestClient(_app())
    resp = client.get("/api/v1/providers/aws/instance-catalog")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"normal_gpu", "heavy_gpu", "cpu"}


def test_aws_instance_catalog_entries_have_required_shape():
    client = TestClient(_app())
    body = client.get("/api/v1/providers/aws/instance-catalog").json()
    sample = body["normal_gpu"][0]
    for key in ("name", "cls", "vcpu", "ram_gb", "gpu_count",
                "gpu_model", "gpu_ram_gb", "price_per_hour"):
        assert key in sample


def test_aws_instance_catalog_cpu_entries_have_zero_gpu():
    client = TestClient(_app())
    body = client.get("/api/v1/providers/aws/instance-catalog").json()
    for it in body["cpu"]:
        assert it["gpu_count"] == 0
        assert it["gpu_model"] is None


def test_aws_instance_catalog_shape_stable_across_calls():
    """The frontend caches via TanStack Query; shape must be deterministic."""
    client = TestClient(_app())
    body1 = client.get("/api/v1/providers/aws/instance-catalog").json()
    body2 = client.get("/api/v1/providers/aws/instance-catalog").json()
    assert body1 == body2
