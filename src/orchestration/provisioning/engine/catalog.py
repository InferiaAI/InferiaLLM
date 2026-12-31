"""Operator-owned allowlist for installed compute adapters.

Loading a plugin executes Python. Only installed distributions and operator
configuration participate. No module name, file or URL comes from a pool request.
"""
from __future__ import annotations

import inspect
import os
import re
from importlib.metadata import entry_points
from pathlib import Path

import yaml

from .base import AdapterType, ProviderAdapter, ProviderCapabilities

GROUP = "inferia.compute"
NAME = re.compile(r"[a-z][a-z0-9_-]{0,62}")


class ProviderConfigError(ValueError):
    pass


def _sites() -> dict[str, str]:
    """Named fleets use the worker protocol, without cloud SDKs."""
    path = os.getenv("INFERIA_WORKER_SITES_FILE")
    if not path:
        return {}
    try:
        sites = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise ProviderConfigError("Cannot read INFERIA_WORKER_SITES_FILE") from None
    if not isinstance(sites, dict) or not sites:
        raise ProviderConfigError("Expected a mapping of worker site IDs to labels")
    for name, label in sites.items():
        if (not isinstance(name, str) or not NAME.fullmatch(name) or name == "on_prem"
                or not isinstance(label, str) or not 1 <= len(label.strip()) <= 100):
            raise ProviderConfigError("Invalid worker site ID or label")
    return sites


def load_providers(selection: str | None = None) -> dict[str, type[ProviderAdapter]]:
    if selection is None:
        selection = os.environ.get("INFERIA_COMPUTE_PROVIDERS", "worker")
    names = [part.strip() for part in selection.split(",")]
    if any(not NAME.fullmatch(name) or name == "on_prem" for name in names):
        raise ProviderConfigError("Invalid compute provider ID (use worker for on_prem)")
    if len(set(names)) != len(names):
        raise ProviderConfigError("Duplicate ID in INFERIA_COMPUTE_PROVIDERS")

    plugins = entry_points(group=GROUP)
    sites = _sites()
    if sites.keys() & {ep.name for ep in plugins}:
        raise ProviderConfigError("Worker site ID conflicts with an installed plugin")
    enabled = {}
    for name in names:
        if name in sites:
            from providers.worker.worker_adapter import WorkerAdapter

            enabled[name] = type("WorkerSite", (WorkerAdapter,), {
                "DISPLAY_NAME": sites[name].strip(), "POOL_MODE": "cluster",
            })
            continue
        matches = [ep for ep in plugins if ep.name == name]
        if len(matches) != 1:
            reason = "not installed" if not matches else "ambiguous"
            raise ProviderConfigError(f"Compute plugin {name!r} is {reason} in {GROUP}")
        try:
            cls = matches[0].load()
        except ImportError as exc:
            raise ProviderConfigError(
                f"Cannot import compute plugin {name!r}. Install its dependencies "
                f"or remove it from INFERIA_COMPUTE_PROVIDERS (missing {exc.name})."
            ) from exc
        if (not inspect.isclass(cls) or not issubclass(cls, ProviderAdapter)
                or inspect.isabstract(cls) or not isinstance(cls.ADAPTER_TYPE, AdapterType)
                or not isinstance(cls.CAPABILITIES, ProviderCapabilities)):
            raise ProviderConfigError(f"Invalid compute adapter for {name!r}")
        if cls.POOL_MODE not in ("worker", "direct", "cluster", "aws"):
            raise ProviderConfigError(f"Invalid pool mode for {name!r}")
        if cls.CREDENTIAL_MODE not in ("managed", "operator", "none"):
            raise ProviderConfigError(f"Invalid credential mode for {name!r}")
        if cls.POOL_MODE == "direct" and not cls.CAPABILITIES.supports_direct_provisioning:
            raise ProviderConfigError(f"Direct provisioning disabled for {name!r}")
        if cls.POOL_MODE == "aws" and name != "aws":
            raise ProviderConfigError("The AWS reconciler only accepts the aws provider")
        enabled[name] = cls
    if "worker" in enabled:
        enabled["on_prem"] = enabled["worker"]
    return enabled
