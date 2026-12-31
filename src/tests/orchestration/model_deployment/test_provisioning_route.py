from __future__ import annotations

"""Unit tests for _provisioning_route — the capability-based provider router.

Tests use the REAL adapter registry (no mocks) so the capability matrix is
exercised as it stands in production. This means importing deployment_server
must succeed; if heavy side-effects block the import, report rather than hack.
"""
import pytest
from fastapi import HTTPException
from orchestration.models.model_deployment.deployment_server import _provisioning_route


# ---------------------------------------------------------------------------
# Happy-path: every registered provider routes to the correct bucket
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "provider,expected",
    [
        ("aws", "reconciler"),
        ("gcp", "self_register"),
        ("azure", "self_register"),
        ("nosana", "direct_adapter"),
        ("k8s", "direct_adapter"),
        ("worker", "self_register"),
        ("on_prem", "self_register"),
    ],
)
def test_route_by_provider(provider, expected):
    assert _provisioning_route(provider, {}) == expected


# ---------------------------------------------------------------------------
# pool_meta agent_kind override
# ---------------------------------------------------------------------------
def test_worker_pool_overrides_to_self_register():
    """agent_kind=worker must short-circuit even for a cloud provider."""
    assert _provisioning_route("aws", {"agent_kind": "worker"}) == "self_register"


# ---------------------------------------------------------------------------
# Unknown provider fallback
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", ["does-not-exist", "akash", ""])
def test_unknown_provider_is_never_enqueued(provider):
    with pytest.raises(HTTPException) as error:
        _provisioning_route(provider, {})
    assert error.value.status_code == 422


def test_none_pool_meta_treated_as_empty():
    """None pool_meta must not raise — treated as an empty dict (reconciler for aws)."""
    assert _provisioning_route("aws", None) == "reconciler"


# ---------------------------------------------------------------------------
# Direct adapters own their lifecycle even if supplied worker metadata.
@pytest.mark.parametrize("provider", ["nosana", "k8s"])
def test_metadata_cannot_bypass_the_operator_selected_direct_adapter(provider):
    assert _provisioning_route(provider, {"agent_kind": "worker"}) == "direct_adapter"
