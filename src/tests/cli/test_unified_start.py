"""Composition of the unified web service, orchestration and optional helpers."""

import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

import cli
from common.service_ports import validate_listener_ports
from orchestration.provisioning.engine import registry
from orchestration.provisioning.engine.base import (
    ProviderCapabilities,
    ProviderCompanion,
)
from orchestration.provisioning.engine.catalog import ProviderConfigError
from providers.worker.worker_adapter import WorkerAdapter


@pytest.fixture(autouse=True)
def worker_only(monkeypatch):
    monkeypatch.setattr(registry, "ADAPTER_REGISTRY", registry.load_providers("worker"))
    for key in ("INFERIA_INPROC_DEPLOYMENT_WORKER", "APP_PORT", "HTTP_PORT", "GRPC_PORT"):
        monkeypatch.delenv(key, raising=False)


def test_default_stack_has_one_web_listener_and_no_helpers():
    assert cli._unified_process_specs() == [
        ("unified-web", cli.run_unified_web),
        ("orchestration-api", cli.run_orchestration_service),
    ]


def test_worker_only_start_does_not_import_optional_plugin(monkeypatch):
    monkeypatch.setenv("INFERIA_COMPUTE_PROVIDERS", "worker")
    subprocess.run(
        [sys.executable, "-c", """
import sys, cli
cli._unified_process_specs()
assert "inferia_nosana" not in sys.modules
"""],
        check=True,
    )


@pytest.fixture
def optional_service(monkeypatch):
    class Adapter(WorkerAdapter):
        COMPANION = ProviderCompanion(
            run=Mock(), check=Mock(), build=Mock(), ports=(("HELPER_PORT", "3022"),)
        )

    monkeypatch.setattr(registry, "ADAPTER_REGISTRY", {"test": Adapter, "alias": Adapter})
    monkeypatch.delenv("HELPER_PORT", raising=False)
    return Adapter.COMPANION


def test_standalone_worker_and_one_helper_per_adapter(monkeypatch, optional_service):
    monkeypatch.setenv("INFERIA_INPROC_DEPLOYMENT_WORKER", "0")
    specs = cli._unified_process_specs("dev")
    assert [name for name, _ in specs] == [
        "unified-web", "orchestration-api", "orchestration-worker", "test-sidecar",
    ]
    targets = dict(specs)
    assert targets["orchestration-worker"] is cli.run_worker
    queue = Mock()
    targets["test-sidecar"](queue)
    optional_service.check.assert_called_once_with("dev")
    optional_service.run.assert_called_once_with(queue, env="dev")


def test_only_development_init_builds_enabled_helpers(monkeypatch, optional_service):
    monkeypatch.setattr("cli.init.init_databases", Mock())
    monkeypatch.setattr(cli, "build_dashboard", Mock())
    cli.run_init()
    optional_service.build.assert_not_called()
    cli.run_init("dev")
    optional_service.build.assert_called_once_with()


def test_missing_required_companion_reports_provider(monkeypatch):
    class Incomplete(WorkerAdapter):
        CAPABILITIES = ProviderCapabilities(requires_sidecar=True)

    monkeypatch.setattr(registry, "ADAPTER_REGISTRY", {"incomplete": Incomplete})
    with pytest.raises(ProviderConfigError, match="incomplete.*companion"):
        cli._unified_process_specs()


@pytest.mark.parametrize("start", [cli.run_all, cli.run_orchestration_stack])
def test_failed_companion_preflight_stops_entire_start(monkeypatch, optional_service, start):
    monkeypatch.setattr(cli, "_supervise", Mock())
    optional_service.check.side_effect = RuntimeError("missing dependency")
    with pytest.raises(RuntimeError, match="missing dependency"):
        start()
    optional_service.check.assert_called_once_with("production")
    cli._supervise.assert_not_called()


def test_only_enabled_listeners_reserve_ports(monkeypatch, optional_service):
    monkeypatch.setenv("HELPER_PORT", "8000")
    cli._orchestration_process_specs()
    with pytest.raises(ValueError, match="HELPER_PORT and APP_PORT"):
        cli._unified_process_specs()
    monkeypatch.setenv("HELPER_PORT", "8080")
    with pytest.raises(ValueError, match="HELPER_PORT and HTTP_PORT"):
        cli._orchestration_process_specs()


def test_port_collisions_and_invalid_values_fail_before_start(monkeypatch):
    monkeypatch.setenv("APP_PORT", "8080")
    with pytest.raises(ValueError, match="APP_PORT and HTTP_PORT"):
        validate_listener_ports()
    monkeypatch.setenv("APP_PORT", "8181")
    with pytest.raises(ValueError, match="Multiple listeners configured with HTTP_PORT"):
        validate_listener_ports(extra_ports=[("HTTP_PORT", "9001")])
    for port in ("0", "65536", "wrong"):
        monkeypatch.setenv("GRPC_PORT", port)
        with pytest.raises(ValueError, match="GRPC_PORT"):
            validate_listener_ports()


@pytest.mark.parametrize("port", [8000, 9100])
def test_unified_services_use_mount_prefixes(monkeypatch, port):
    monkeypatch.delenv("API_GATEWAY_URL", raising=False)
    monkeypatch.delenv("INFERENCE_URL", raising=False)
    cli._set_unified_loopback_env(port)
    assert os.environ["API_GATEWAY_URL"] == f"http://localhost:{port}/api"
    assert os.environ["INFERENCE_URL"] == f"http://localhost:{port}/inf"


def test_loopback_env_does_not_override_explicit(monkeypatch):
    monkeypatch.setenv("API_GATEWAY_URL", "http://gw.internal:8000")
    monkeypatch.setenv("INFERENCE_URL", "http://inf.internal:8001")
    cli._set_unified_loopback_env(8000)
    assert os.environ["API_GATEWAY_URL"] == "http://gw.internal:8000"
    assert os.environ["INFERENCE_URL"] == "http://inf.internal:8001"
