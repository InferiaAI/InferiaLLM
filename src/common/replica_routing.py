"""Shared routing contract between the control plane, gateway and Envoy CDS."""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class RoutingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="INFERIA_", env_file=".env", extra="ignore"
    )
    worker_routing: Literal["default", "prefix"] = "default"
    prefix_chars: int = Field(512, ge=128, le=4096)
    prefix_load_skew: int = Field(1, ge=0, le=64)


routing = RoutingSettings()
MAX_REPLICAS = 256


def replica_cluster(deployment_id: str, node_id: str) -> str:
    """Both IDs come from UUID columns, never the client or deployment name."""
    return f"replica-{deployment_id}-{node_id}"
