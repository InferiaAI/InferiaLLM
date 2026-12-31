"""Compute lifecycle and discovery for the current operator configuration."""
import logging
from typing import Optional

from .catalog import load_providers

logger = logging.getLogger(__name__)
ADAPTER_REGISTRY = load_providers()
_ADAPTER_ALIASES = {"on_prem"}


def adapter_class(provider: str):
    cls = ADAPTER_REGISTRY.get(provider)
    if cls is None:
        raise ValueError(
            f"Compute provider {provider!r} is disabled or unknown. "
            f"Available: {sorted(set(ADAPTER_REGISTRY) - _ADAPTER_ALIASES)}"
        )
    return cls


def get_adapter(provider: str):
    return adapter_class(provider)()


def is_direct_provision_provider(provider: Optional[str]) -> bool:
    cls = ADAPTER_REGISTRY.get(provider)
    return bool(cls and cls.POOL_MODE == "direct")


def is_ephemeral_provider(provider: str) -> bool:
    cls = ADAPTER_REGISTRY.get(provider)
    return bool(cls and cls.CAPABILITIES.is_ephemeral)


def provider_prefers_origin_model_fetch(provider: Optional[str]) -> bool:
    """Should a deploy on ``provider`` fetch model weights from origin
    (huggingface.co) directly, bypassing the control-plane HF mirror?

    True iff the provider's adapter CAPABILITIES set
    ``prefers_origin_model_fetch`` — currently the public-cloud providers
    (aws/gcp/azure), whose VMs have direct internet egress. Air-gapped /
    DePIN / self-hosted providers return False and keep the cache-first
    mirror. Gates both the per-deploy cache pre-warm and the mirror injection
    into the load spec.

    Reads CLASS attributes only — must NOT instantiate the adapter (mirrors
    :func:`is_direct_provision_provider`; cloud adapters read pulumi settings
    and k8s loads kubeconfig at __init__). Unknown / falsy providers → False.
    """
    if not provider:
        return False
    cls = ADAPTER_REGISTRY.get(provider)
    if cls is None:
        return False
    caps = getattr(cls, "CAPABILITIES", None)
    return bool(caps is not None and getattr(caps, "prefers_origin_model_fetch", False))


async def _deprovision_direct_node(
    node_row: dict,
    *,
    pool_credential_name: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    """Stop the external DePIN job a node row points at, before its inventory
    row is marked terminated.

    Reads ``provider`` + ``provider_instance_id`` from ``node_row`` and calls
    ``get_adapter(provider).deprovision_node(...)`` with the pool's credential
    name. This is a fast sidecar call for Nosana, so callers ``await`` it
    inline (NOT the 202/async pulumi-destroy pattern).

    Returns:
        ``(True, None)``  — deprovision succeeded, OR was skipped because the
                node never provisioned an external job (no
                ``provider_instance_id`` or a ``placeholder:`` sentinel). The
                caller may safely mark the node terminated.
        ``(False, err)`` — ``deprovision_node`` raised. ``err`` is
                ``str(exc)`` for the caller to record as
                ``metadata.deprovision_error``. An ERROR is also logged
                flagging a POSSIBLE LEAKED external job (provider + instance
                id) so ops can see it; the caller should stamp a
                ``deprovision_failed`` marker (with ``err``) but STILL mark
                the node terminated (a stuck external job is visible via the
                marker + error rather than wedging the row forever).
    """
    provider = node_row.get("provider")
    pii = node_row.get("provider_instance_id")
    if not pii or str(pii).startswith("placeholder:"):
        logger.info(
            "_deprovision_direct_node: skipping deprovision for provider=%s "
            "(no external job: provider_instance_id=%r)",
            provider, pii,
        )
        return True, None
    try:
        adapter = get_adapter(provider)
        await adapter.deprovision_node(
            provider_instance_id=pii,
            provider_credential_name=pool_credential_name,
        )
        return True, None
    except Exception as exc:
        logger.error(
            "_deprovision_direct_node: deprovision_node FAILED for provider=%s "
            "provider_instance_id=%s — POSSIBLE LEAKED external job still "
            "running and billing; ops must verify/stop it manually",
            provider, pii, exc_info=True,
        )
        return False, str(exc)


def get_registered_providers() -> list:
    return list(ADAPTER_REGISTRY.keys())


def get_provider_info() -> dict:
    info = {}
    for name, cls in ADAPTER_REGISTRY.items():
        if name in _ADAPTER_ALIASES:
            continue
        info[name] = {
            "adapter_type": cls.ADAPTER_TYPE,
            "display_name": cls.DISPLAY_NAME or name,
            "description": cls.DESCRIPTION,
            "pool_mode": cls.POOL_MODE,
            "credential_mode": cls.CREDENTIAL_MODE,
            "capabilities": cls.CAPABILITIES.to_dict(),
        }
    return info
