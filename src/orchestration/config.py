"""
Orchestration Service Configuration
"""

import os
from typing import Any, ClassVar, Optional
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from common.service_ports import depin_sidecar_url
from common.worker_compose import DEFAULT_WORKER_IMAGE, DEFAULT_WORKER_TAG


class ProviderSettings(BaseSettings):
    """Provider-specific configuration settings."""

    # Nosana Configuration
    nosana_sidecar_url: str = Field(
        default_factory=lambda: depin_sidecar_url(env_var="NOSANA_SIDECAR_URL"),
        validation_alias="NOSANA_SIDECAR_URL",
    )
    nosana_discovery_url: str = Field(
        default="https://dashboard.k8s.prd.nos.ci/api/markets",
        validation_alias="NOSANA_DISCOVERY_URL",
    )
    nosana_internal_api_key: str = Field(
        default="", validation_alias="NOSANA_INTERNAL_API_KEY"
    )

    # Kubernetes Configuration
    k8s_namespace: str = Field(default="default", validation_alias="K8S_NAMESPACE")
    k8s_config_path: Optional[str] = Field(
        default=None, validation_alias="K8S_CONFIG_PATH"
    )

    # AWS/Cloud Configuration
    aws_region: str = Field(default="us-east-1", validation_alias="AWS_REGION")
    aws_access_key_id: str = Field(default="", validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: str = Field(
        default="", validation_alias="AWS_SECRET_ACCESS_KEY"
    )

    # GCP Configuration
    gcp_project_id: str = Field(default="", validation_alias="GCP_PROJECT_ID")
    gcp_region: str = Field(default="us-central1", validation_alias="GCP_REGION")
    gcp_service_account_json: str = Field(
        default="", validation_alias="GCP_SERVICE_ACCOUNT_JSON"
    )


class Settings(BaseSettings):
    """Application settings.

    Source precedence (highest → lowest): init/CLI > env > .env > pydantic defaults.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # App info
    app_name: str = "Orchestration Service"
    app_version: str = "0.1.0"
    environment: str = Field(default="development", validation_alias="ENVIRONMENT")

    # Server settings
    host: str = Field(default="0.0.0.0", validation_alias="HOST")
    http_port: int = Field(default=8080, validation_alias="HTTP_PORT")
    grpc_port: int = Field(default=50051, validation_alias="GRPC_PORT")

    # Database
    db_pool_min: int = Field(default=2, ge=1, validation_alias="ORCHESTRATION_DB_POOL_MIN")
    db_pool_max: int = Field(default=20, ge=1, validation_alias="ORCHESTRATION_DB_POOL_MAX")

    @model_validator(mode="after")
    def validate_pool_bounds(self):
        if self.db_pool_min > self.db_pool_max:
            raise ValueError("ORCHESTRATION_DB_POOL_MIN must not exceed ORCHESTRATION_DB_POOL_MAX")
        return self

    postgres_dsn: str = Field(
        default="postgresql://inferia:inferia@localhost:5432/inferia",
        validation_alias="DATABASE_URL",
    )
    # Pydantic will check DATABASE_URL first.
    # If using POSTGRES_DSN env var, explicit support could be added via alias_priority
    # but Pydantic standardizes on one usually. We'll stick to typical pattern.

    @field_validator("postgres_dsn")
    @classmethod
    def _bare_pg_scheme(cls, v: str) -> str:
        """Normalize a SQLAlchemy-style DSN to the bare driver for asyncpg.

        Orchestration passes ``postgres_dsn`` straight to ``asyncpg.create_pool``,
        which ONLY accepts ``postgresql://`` / ``postgres://`` and REJECTS a
        SQLAlchemy scheme like ``postgresql+asyncpg://`` ("invalid DSN: scheme is
        expected to be either postgresql or postgres"). The api_gateway adds the
        ``+asyncpg`` suffix itself, so a single shared ``DATABASE_URL`` is written
        bare; this strips any ``+driver`` so orchestration tolerates either form.
        """
        if isinstance(v, str) and "://" in v:
            scheme, rest = v.split("://", 1)
            if "+" in scheme:
                return f"{scheme.split('+', 1)[0]}://{rest}"
        return v

    # Redis
    redis_host: str = Field(default="localhost", validation_alias="REDIS_HOST")
    redis_port: int = Field(default=6379, validation_alias="REDIS_PORT")
    redis_username: str = Field(default="", validation_alias="REDIS_USERNAME")
    redis_password: str = Field(default="", validation_alias="REDIS_PASSWORD")

    # Filtration (shared DB)
    api_gateway_database_url: str = Field(
        default="", validation_alias="API_GATEWAY_DATABASE_URL"
    )

    # Provider Settings (backward compatibility)
    nosana_sidecar_url: str = Field(
        default_factory=lambda: depin_sidecar_url(env_var="NOSANA_SIDECAR_URL"),
        validation_alias="NOSANA_SIDECAR_URL",
    )

    internal_api_key: str = Field(default="", validation_alias="INTERNAL_API_KEY")

    secret_encryption_key: str = Field(
        default="", validation_alias="SECRET_ENCRYPTION_KEY"
    )

    # Ephemeral Provider Failure Detection
    ephemeral_failure_threshold_minutes: int = Field(
        default=10, validation_alias="EPHEMERAL_FAILURE_THRESHOLD_MINUTES"
    )

    # Default Provider Settings
    default_readiness_timeout: int = Field(
        default=300, validation_alias="DEFAULT_READINESS_TIMEOUT"
    )
    default_polling_interval: int = Field(
        default=20, validation_alias="DEFAULT_POLLING_INTERVAL"
    )

    # Dedicated hosts build apps/worker locally. Cloud hosts need a registry.
    worker_image: str = Field(
        default=DEFAULT_WORKER_IMAGE,
        validation_alias="INFERIA_WORKER_IMAGE",
    )
    worker_image_tag: str = Field(
        default=DEFAULT_WORKER_TAG,
        validation_alias="INFERIA_WORKER_IMAGE_TAG",
    )
    bootstrap_token_ttl_seconds: int = Field(
        default=3600,
        validation_alias="INFERIA_BOOTSTRAP_TOKEN_TTL_SECONDS",
    )
    control_plane_external_url: str = Field(
        default="",
        validation_alias=AliasChoices("INFERIA_CONTROL_PLANE_EXTERNAL_URL", "CONTROL_PLANE_EXTERNAL_URL"),
        description="Public URL workers use to reach /v1/workers/register",
    )
    pulumi_state_dir: str = Field(
        default="/var/lib/inferia/pulumi-state",
        validation_alias="INFERIA_PULUMI_STATE_DIR",
        description="Filesystem path where Pulumi local-backend state is persisted.",
    )
    pulumi_passphrase: str = Field(
        default="",
        validation_alias="INFERIA_PULUMI_PASSPHRASE",
        description="PULUMI_CONFIG_PASSPHRASE — empty disables stack-config secrets.",
    )

    # Model Cache
    model_cache_dir: str = Field(
        default="/var/lib/inferia/models", validation_alias="INFERIA_MODEL_CACHE_DIR"
    )
    model_cache_max_gb: int = Field(
        default=100, validation_alias="INFERIA_MODEL_CACHE_MAX_GB"
    )
    hf_token: str = Field(default="", validation_alias="INFERIA_HF_TOKEN")
    model_mirror_base: str = Field(
        default="", validation_alias="INFERIA_MODEL_MIRROR_BASE"
    )
    model_egress: bool = Field(
        default=True,
        validation_alias="INFERIA_MODEL_EGRESS",
        description="False declares an install with no route to huggingface.co "
                    "or registry.ollama.ai; the cache is then filled by import "
                    "only and every miss fails fast.",
    )

    @model_validator(mode="after")
    def _egress_off_needs_a_mirror(self):
        if not self.model_egress and not self.model_mirror_base.strip():
            raise ValueError(
                "INFERIA_MODEL_EGRESS=false requires INFERIA_MODEL_MIRROR_BASE: "
                "an empty base leaves the mirror dormant, so every worker would "
                "be sent to an origin this install cannot reach"
            )
        return self

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def is_production(self) -> bool:
        """Check if running in production environment."""
        return getattr(self, "environment", "development") == "production"


settings = Settings()
