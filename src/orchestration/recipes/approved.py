"""Site-approved deployment plans. Only identifiers and a content digest cross the write API."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from orchestration.messaging.uri_validation import validate_hf_revision
from orchestration.models.model_deployment.artifacts import ENGINE_PIPELINE_MAP, HF_RECIPES
from orchestration.models.model_deployment.vllm_settings import invalid_settings

CATALOG_ENV = "INFERIA_DEPLOYMENT_RECIPES_FILE"
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")]
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class RecipeLaunch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pool_id: UUID
    recipe_id: Slug
    digest: Digest
    model_name: Slug


class Settings(BaseModel):
    """Only typed launch parameters, never credentials, scripts, images or arbitrary flags."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    max_model_len: int | None = Field(None, gt=0)
    max_num_seqs: int | None = Field(None, gt=0)
    max_num_batched_tokens: int | None = Field(None, gt=0)
    gpu_memory_utilization: float | None = Field(None, gt=0, le=1)
    enable_prefix_caching: bool | None = None
    enforce_eager: bool | None = None
    dtype: str | None = None
    kv_cache_dtype: str | None = None
    quantization: str | None = None

    @model_validator(mode="after")
    def check_runtime(self) -> Self:
        values = self.model_dump(exclude_none=True)
        errors = invalid_settings(values)
        if errors or "" in values.values():
            raise ValueError("Invalid runtime settings")
        if (
            self.max_num_batched_tokens
            and self.max_num_seqs
            and self.max_num_batched_tokens < self.max_num_seqs
        ):
            raise ValueError("Token budget must accommodate the sequence count")
        return self


class AutoscalingTargets(BaseModel):
    """What a deployment is held to when auto_replica_enabled is set.

    The k8s adapter reads these from `configuration` under the `autoscale_`
    names, so `as_configuration` is the only shape that reaches KEDA.
    """

    p95_seconds: int | None = Field(default=None, ge=1, le=300)
    max_replicas: int | None = Field(default=None, ge=1, le=50)
    in_flight_per_replica: int | None = Field(default=None, ge=1, le=100)
    min_samples: int | None = Field(default=None, ge=1, le=1000)

    def as_configuration(self) -> dict:
        return {
            f"autoscale_{name}": value
            for name, value in (
                ("p95_seconds", self.p95_seconds),
                ("max_replicas", self.max_replicas),
                ("in_flight_per_replica", self.in_flight_per_replica),
                ("min_samples", self.min_samples),
            )
            if value is not None
        }


class SiteScaling(AutoscalingTargets):
    model_config = ConfigDict(extra="forbid", strict=True)


class ApprovedRecipe(BaseModel):
    model_config = ConfigDict(
        extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True
    )
    id: Slug
    name: str = Field(min_length=1, max_length=100)
    pool_id: UUID
    provider: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    model: str = Field(
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*(/[a-zA-Z0-9][a-zA-Z0-9_.-]*)?(:[a-zA-Z0-9_.-]+)?$",
        max_length=200,
    )
    model_type: Literal[
        "inference",
        "embedding",
        "rerank",
        "image_generation",
        "video_generation",
        "audio_generation",
    ] = "inference"
    engine: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    source: Literal["weights", "endpoint", "release"] = "weights"
    revision: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
    gpu_per_replica: int = Field(ge=1, le=256, strict=True)
    settings: Settings = Field(default_factory=Settings)
    evidence: str | None = Field(None, min_length=1, max_length=240)
    hf_token_name: str | None = Field(None, min_length=1, max_length=100)
    ami_id: str | None = Field(None, pattern="^ami-[0-9a-f]{8,17}$")
    autoscaling: SiteScaling | None = None

    @property
    def pinned_weights(self) -> bool:
        return self.source == "weights"

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if self.revision.lower() in {"main", "latest", "head"}:
            raise ValueError("Choose a specific release")
        if (self.engine == "vllm" and self.source == "release") or (
            self.engine != "vllm" and self.pinned_weights
        ):
            raise ValueError("Select a supported runtime for the model source")
        tasks = ENGINE_PIPELINE_MAP.get(self.engine)
        if self.source != "endpoint" and tasks and self.model_type not in tasks:
            raise ValueError("Select a model type supported by this runtime")
        if self.source != "endpoint" and self.engine in HF_RECIPES and ":" in self.model:
            raise ValueError("Use a model repository without a tag")
        if self.pinned_weights:
            validate_hf_revision(self.revision)
            if self.model_type != "inference" and self.settings.enable_prefix_caching:
                raise ValueError("Prefix caching requires a generative chat recipe")
        elif self.settings.model_dump(exclude_none=True) or self.hf_token_name:
            raise ValueError(
                "Runtime settings and named tokens require pinned vLLM weights"
            )
        if self.autoscaling is not None and not self.autoscaling.as_configuration():
            raise ValueError("Specify a scaling target")
        return self

    @property
    def digest(self) -> str:
        serialized = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(serialized.encode()).hexdigest()

    def public(self) -> dict:
        settings = self.settings.model_dump(exclude_none=True)
        if self.autoscaling:
            settings.update(self.autoscaling.as_configuration())
        return dict(
            id=self.id,
            digest=self.digest,
            name=self.name,
            model=self.model,
            model_type=self.model_type,
            engine=self.engine,
            revision=self.revision,
            source=self.source,
            replicas=1,
            gpu_per_replica=self.gpu_per_replica,
            settings=settings,
            evidence=self.evidence,
        )


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    version: Literal[1]
    recipes: list[ApprovedRecipe] = Field(max_length=2000)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({(r.pool_id, r.id) for r in self.recipes}) != len(self.recipes):
            raise ValueError("Duplicate recipe in a pool")
        return self


def configured() -> bool:
    return bool(os.environ.get(CATALOG_ENV))


def _unique_fields(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("Duplicate field in deployment recipes")
    return obj


def read_catalog(path: Path) -> Catalog:
    with path.open("rb") as source:
        data = source.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("Recipe file too large")
    return Catalog.model_validate(json.loads(data, object_pairs_hook=_unique_fields))


def for_pool(pool_id: UUID, pool, adapter) -> list[ApprovedRecipe]:
    path = os.environ.get(CATALOG_ENV)
    if not path:
        return []
    catalog = read_catalog(Path(path))
    features = adapter.get_capabilities().features
    return [
        r
        for r in catalog.recipes
        if r.pool_id == pool_id
        # Historical dashboard pools store the built-in worker as on_prem.
        # Do not collapse independently named sites using the same protocol.
        and (
            r.provider == pool["provider"]
            or {r.provider, pool["provider"]} == {"worker", "on_prem"}
        )
        and r.gpu_per_replica <= int(pool.get("gpu_count", 1) or 0)
        and (not r.pinned_weights or features.get("pinned_weights"))
        and (adapter.POOL_MODE != "aws" or not r.pinned_weights or r.ami_id)
        and (r.source == "endpoint") == bool(features.get("existing_endpoint"))
        and (not r.autoscaling or features.get("native_k8s"))
        and (not r.ami_id or adapter.POOL_MODE == "aws")
        and (
            not features.get("recipe_engines") or r.engine in features["recipe_engines"]
        )
        and (
            not features.get("recipe_types") or r.model_type in features["recipe_types"]
        )
    ]


def main():
    """Validate an operator file offline without running a server."""
    import argparse

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        catalog = read_catalog(args.path)
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(str(exc))
    for recipe in catalog.recipes:
        print(recipe.pool_id, recipe.id, recipe.digest)
    print(f"{len(catalog.recipes)} recipes validated")


if __name__ == "__main__":
    main()
