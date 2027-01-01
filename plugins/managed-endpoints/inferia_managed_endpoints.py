"""Attach an operator's existing OpenAI-compatible service by an opaque ID.

An external scheduler (e.g. llm-d) owns the service and its replicas. This
plugin owns only the binding. Detaching it never destroys a shared resource.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from orchestration.provisioning.engine.base import (
    AdapterType, ProviderAdapter, ProviderCapabilities,
)


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    origin: str
    model: str = Field(min_length=1)
    model_type: Literal["inference", "embedding", "rerank"] = "inference"
    organization: str = Field(min_length=1)

    @field_validator("origin")
    @classmethod
    def validate_origin(cls, value):
        parsed = urlsplit(value)
        if (not parsed.hostname or parsed.username is not None or parsed.query
                or parsed.fragment or parsed.path not in ("", "/")
                or parsed.port == 0 or any(c.isspace() or c == "\\" for c in value)):
            raise ValueError("expected an origin without credentials, path or query")
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1"}
        ):
            raise ValueError("use HTTPS outside loopback")
        return value.rstrip("/")


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    version: Literal[1]
    endpoints: dict[str, Endpoint] = Field(min_length=1)

    @field_validator("endpoints")
    @classmethod
    def validate_ids(cls, endpoints):
        for key in endpoints:
            if not key or len(key) > 63 or not key.isascii() or not key.replace("-", "").isalnum():
                raise ValueError("expected an alphanumeric resource ID with optional hyphens")
        return endpoints


class ManagedEndpoint(ProviderAdapter):
    DISPLAY_NAME = "Managed endpoints"
    DESCRIPTION = "Attach an existing inference service using its operator-assigned resource ID."
    ADAPTER_TYPE = AdapterType.CLOUD
    CAPABILITIES = ProviderCapabilities(
        is_ephemeral=True, prefers_origin_model_fetch=True,
        readiness_timeout_seconds=10, features={
            "external_scaling": True, "existing_endpoint": True,
            "recipe_engines": ["vllm"], "recipe_types": ["inference", "embedding", "rerank"],
        },
    )

    def __init__(self):
        path = os.environ.get("INFERIA_ENDPOINTS_FILE")
        if not path:
            raise ValueError("INFERIA_ENDPOINTS_FILE is required for managed endpoints")
        self.targets = Catalog.model_validate(yaml.safe_load(Path(path).read_text())).endpoints

    async def discover_resources(self):
        # Listing is not tenant scoped. Operators distribute resource IDs privately.
        return []

    async def provision_node(self, *, pool_id, metadata, **kwargs):
        # The pool stores the operator resource ID. GPU type is only a label.
        target = self.targets.get(pool_id)
        if (not target or target.organization != metadata.get("organization_id")
                or target.model != metadata.get("model_id")
                or target.model_type != metadata.get("model_type", "inference")
                or metadata.get("engine") != "vllm"):
            raise ValueError("No managed vLLM endpoint for this organization, resource, model and task")
        binding = f'{pool_id}:{UUID(metadata["deployment_id"])}'
        return {
            "provider": "managed", "provider_instance_id": binding,
            "gpu_total": metadata.get("gpu_allocated", 0),
            "node_class": "managed", "metadata": {"resource": pool_id},
        }

    async def wait_for_ready(self, *, provider_instance_id, timeout=10, **kwargs):
        target = self.targets[provider_instance_id.split(":", 1)[0]]
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            res = await client.get(f"{target.origin}/v1/models")
            res.raise_for_status()
            if not any(item.get("id") == target.model for item in res.json()["data"]):
                raise RuntimeError("Managed endpoint is not serving the requested model")
        return target.origin

    async def deprovision_node(self, **kwargs):
        # Infra is operator-owned. Only the inventory binding is deleted.
        return None

    async def get_logs(self, **kwargs):
        return {"logs": []}

    async def get_log_streaming_info(self, **kwargs):
        return {}
