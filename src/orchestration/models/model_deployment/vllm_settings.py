"""vLLM runtime settings: one reading of a deployment's configuration for every path.

The dashboard and API store them at the top of ``configuration``. The nested
``config`` block is the older form the worker reads, so it wins where both set
a key. Leave automatic precision to the engine. Preserve an explicit opt-out
of prefix caching because the worker enables it by default.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional
from orchestration.messaging.uri_validation import validate_hf_revision

logger = logging.getLogger(__name__)

VLLM_ENGINES = frozenset({"vllm", "vllm-omni"})
NON_CHAT_TASKS = ("embedding", "rerank", "audio_generation")

# These become command-line values, so a name can't start with a dash. Inside
# one a dash is fine: "compressed-tensors" is a real quantization.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _positive_int(value: Any) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError
    number = int(value)
    if number <= 0:
        raise ValueError
    return number


def _fraction(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    number = float(value)
    if not 0 < number <= 1:
        raise ValueError
    return number


def _name(value: Any) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise ValueError
    return value


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise ValueError


# configuration key -> (key the engine takes, parser, what a valid value is)
_FIELDS = {
    "max_model_len": ("max_model_len", _positive_int, "a positive whole number"),
    "max_num_seqs": ("max_num_seqs", _positive_int, "a positive whole number"),
    "max_num_batched_tokens": ("max_num_batched_tokens", _positive_int, "a positive whole number"),
    "enable_prefix_caching": ("enable_prefix_caching", _flag, "true or false"),
    "gpu_memory_utilization": ("gpu_memory_utilization", _fraction, "a number above 0, up to 1"),
    "gpu_util": ("gpu_memory_utilization", _fraction, "a number above 0, up to 1"),
    "dtype": ("dtype", _name, "a data type name"),
    "kv_cache_dtype": ("kv_cache_dtype", _name, "a data type name"),
    "quantization": ("quantization", _name, "a quantization name"),
    "enforce_eager": ("enforce_eager", _flag, "true or false"),
    "trust_remote_code": ("trust_remote_code", _flag, "true or false"),
}


def _as_dict(configuration: Any) -> dict:
    if isinstance(configuration, str):
        try:
            configuration = json.loads(configuration)
        except ValueError:
            return {}
    return configuration if isinstance(configuration, dict) else {}


def revision_from(configuration: Any) -> str | None:
    """Worker specs nest settings in config. A nested override cannot replace a pin."""
    cfg = _as_dict(configuration)
    nested = cfg.get("config")
    if not isinstance(nested, dict):
        nested = {}
    if "revision" in cfg:
        revision = validate_hf_revision(cfg["revision"])
        if "revision" in nested and nested["revision"] != revision:
            raise ValueError("revision conflicts with config.revision")
        return revision
    if "revision" in nested:
        return validate_hf_revision(nested["revision"])
    return None


def _parse(configuration: Any) -> tuple[dict, list[str]]:
    cfg = _as_dict(configuration)
    revision = revision_from(cfg)
    nested = cfg.get("config")
    if not isinstance(nested, dict):
        nested = {}
    # Legacy overrides must go through the same validation as top-level fields.
    cfg = {**cfg, **nested}
    settings = {key: value for key, value in nested.items() if key not in _FIELDS}
    if revision is not None:
        settings["revision"] = revision
    errors: list[str] = []
    for key, (target, parse, expected) in _FIELDS.items():
        raw = cfg.get(key)
        if raw is None or raw == "" or (raw == "auto" and parse is _name):
            continue
        try:
            value = parse(raw)
        except (TypeError, ValueError):
            errors.append(f"{key} must be {expected}")
            continue
        if target == "kv_cache_dtype" and value == "int8":
            errors.append("kv_cache_dtype int8 is unsupported by the pinned vLLM image")
            continue
        if value is False and target != "enable_prefix_caching" and key not in nested:
            continue
        settings.setdefault(target, value)
    if settings.get("model_type") in NON_CHAT_TASKS:
        if settings.get("enable_prefix_caching"):
            errors.append("prefix caching requires a generative chat recipe")
        settings["enable_prefix_caching"] = False
    return settings, errors


def invalid_settings(configuration: Any) -> list[str]:
    """What is wrong with a configuration's settings; empty when it can be used."""
    try:
        return _parse(configuration)[1]
    except ValueError as exc:
        return [str(exc)]


def settings_from(configuration: Any) -> dict:
    """The settings to hand the engine. Rows from before validation may hold a
    bad value. Skip invalid tuning hints, but never discard a revision pin."""
    settings, errors = _parse(configuration)
    if errors:
        logger.warning("Ignoring invalid vLLM settings: %s", "; ".join(errors))
    return settings


async def settings_for_dispatch(
    configuration: Any, artifact_uri: str, hf_token: Optional[str] = None,
) -> dict:
    """settings_from, with what vLLM needs of the model's own context: it refuses
    to start above it. max_model_len is held to it here, and native_max_model_len
    lets the worker hold its GPU-profile default to it too. Unknown changes nothing."""
    from orchestration.models.model_deployment.preflight import fetch_native_max_len

    settings = settings_from(configuration)
    scheme, _, model_id = str(artifact_uri).rpartition("://")
    if scheme not in ("", "hf"):  # only Hugging Face can be asked
        if "revision" in settings:
            raise ValueError("revision requires a Hugging Face model")
        return settings
    if "max_model_len" not in settings and settings.get("model_type") in (
        *NON_CHAT_TASKS, "image_generation", "video_generation",
    ):
        # These tasks use model-specific limits, never the chat GPU profile.
        return settings
    if "revision" in settings:
        native = await fetch_native_max_len(model_id, hf_token, revision=settings["revision"])
    else:
        native = await fetch_native_max_len(model_id, hf_token)
    if not native:
        return settings
    settings["native_max_model_len"] = native
    requested = settings.get("max_model_len")
    try:
        if requested and int(requested) > native:
            logger.info("vLLM max_model_len for %s: %s -> %s", model_id, requested, native)
            settings["max_model_len"] = native
    except (TypeError, ValueError):
        settings.pop("max_model_len")
    return settings
