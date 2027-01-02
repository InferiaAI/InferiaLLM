"""Operator-owned policy for vLLM pods. No cluster or SDK needed for validation."""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


UtcTime = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
_PINNED_IMAGE = r"^[^\s@]+@sha256:[0-9a-f]{64}$"


class WarmWindow(BaseModel):
    """A daily floor for predictable demand, in UTC to avoid clock changes."""

    model_config = ConfigDict(extra="forbid", strict=True)

    start: UtcTime
    end: UtcTime
    replicas: int = Field(ge=2, le=50)

    def trigger(self) -> dict:
        def cron(value):
            hour, minute = map(int, value.split(":"))
            return f"{minute} {hour} * * *"

        return {
            "type": "cron",
            "metadata": {
                "timezone": "UTC", "start": cron(self.start), "end": cron(self.end),
                "desiredReplicas": str(self.replicas),
            },
        }


class VllmProfile(BaseModel):
    """The engine recipe supplies the container. This file describes its cluster."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    version: int = Field(ge=1, le=1)
    image: str | None = Field(default=None, pattern=_PINNED_IMAGE)
    gpu_resource: str = Field(
        default="nvidia.com/gpu",
        pattern=r"^[a-z0-9][a-z0-9.-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*$",
    )
    node_selector: dict[str, str] = Field(default_factory=dict)
    device_group_ids: list[Annotated[int, Field(gt=0, le=2**31 - 1)]] = Field(
        default_factory=list, max_length=2,
    )
    storage_class: str | None = Field(default=None, min_length=1)
    model_cache_gib: int | None = Field(default=None, ge=1, le=16384)
    min_replicas: int = Field(default=1, ge=1, le=50)
    max_replicas: int = Field(default=3, ge=1, le=50)
    max_unavailable: int | None = Field(default=None, ge=1)
    warm_window_utc: WarmWindow | None = None
    scale_down_seconds: int = Field(default=300, ge=0, le=3600)
    lmcache_cpu_gb: int = Field(default=0, ge=0, le=1024)
    llm_d_kv_events: bool = False

    @property
    def uses_rocm(self) -> bool:
        # AMD's device plugin can also advertise product and partition names.
        return self.gpu_resource.startswith("amd.com/")

    def check_image(self, image: str) -> None:
        # Site recipe files can replace the packaged image independently of this profile.
        if self.uses_rocm and not re.fullmatch(_PINNED_IMAGE, image):
            raise ValueError("AMD GPUs require a digest-pinned ROCm image")
        name = image.partition("@")[0].rsplit("/", 1)[-1].partition(":")[0]
        if self.uses_rocm and name == "vllm-openai":
            raise ValueError("AMD GPUs require a ROCm image")
        if self.gpu_resource.startswith("nvidia.com/") and name == "vllm-openai-rocm":
            raise ValueError("NVIDIA GPUs cannot use the ROCm image")

    @model_validator(mode="after")
    def validate_limits(self):
        if self.image:
            self.check_image(self.image)
        if len(set(self.device_group_ids)) != len(self.device_group_ids):
            raise ValueError("Device group IDs must be distinct")
        if self.min_replicas > self.max_replicas:
            raise ValueError("min_replicas exceeds max_replicas")
        if self.max_unavailable is not None and self.max_unavailable >= self.min_replicas:
            raise ValueError("max_unavailable must be lower than min_replicas")
        window = self.warm_window_utc
        if window:
            if window.start == window.end:
                raise ValueError("Warm window start and end must differ")
            if not self.min_replicas < window.replicas <= self.max_replicas:
                raise ValueError("Warm replicas must exceed min_replicas and fit max_replicas")
        if self.lmcache_cpu_gb and not self.image:
            raise ValueError("LMCache needs a digest-pinned image with LMCache installed")
        if self.llm_d_kv_events and self.lmcache_cpu_gb:
            raise ValueError("The llm-d event profile supports only the local vLLM cache")
        return self

    @staticmethod
    def configure_parallelism(settings: dict, deployment: dict, gpus: int) -> None:
        """Use all allocated GPUs. Nested engine settings retain precedence."""
        tp, pp = "tensor_parallel_size", "pipeline_parallel_size"
        for key in (tp, pp):
            if key not in settings and key in deployment:
                settings[key] = deployment[key]
            if key in settings and (type(settings[key]) is not int or settings[key] < 1):
                raise ValueError(f"{key} must be a positive integer")
        if pp not in settings:
            settings.setdefault(tp, gpus)
        if settings.get(tp, 1) * settings.get(pp, 1) != gpus:
            raise ValueError("tensor × pipeline parallel size must equal the GPU allocation")


def load_profile(path: str | None = None) -> VllmProfile | None:
    path = path or os.environ.get("INFERIA_K8S_PROFILE_FILE")
    if not path:
        return None
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read Kubernetes profile {path}") from exc
    return VllmProfile.model_validate(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", help="path to the vLLM profile YAML")
    args = parser.parse_args()
    try:
        profile = load_profile(args.profile)
    except ValueError as exc:
        parser.error(str(exc))
    print(profile.model_dump_json(indent=2))
