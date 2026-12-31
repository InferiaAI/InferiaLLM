"""Lifecycle and process isolation for the optional Nosana service."""

import signal
import subprocess
from unittest.mock import Mock, call

import pytest

import cli
from inferia_nosana import companion
from orchestration.provisioning.engine import registry
from startup_events import ServiceFailed, ServiceStarted, ServiceStarting


@pytest.fixture
def service(monkeypatch, tmp_path):
    for name in (
        "package-lock.json", "tsconfig.json", "node_modules/express/package.json", "dist/server.js",
        "node_modules/ts-node/dist/bin.js", "src/server.ts",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for key in (
        "API_GATEWAY_URL", "ORCHESTRATOR_URL", "ORCHESTRATION_URL", "HTTP_PORT",
        "APP_PORT", "DEPIN_SIDECAR_PORT", "GRPC_PORT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("INTERNAL_API_KEY", "internal")
    monkeypatch.setenv("DATABASE_URL", "private")
    monkeypatch.setattr(companion, "SERVICE", tmp_path)
    monkeypatch.setattr(companion.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(subprocess, "run", Mock())
    launch = Mock()
    launch.return_value.wait.return_value = 23
    monkeypatch.setattr(subprocess, "Popen", launch)
    return launch


@pytest.mark.parametrize("env,cmd,node_env", [
    ("production", ["node", "dist/server.js"], "production"),
    ("dev", ["node", "node_modules/ts-node/dist/bin.js", "src/server.ts"], "development"),
])
def test_enabled_plugin_launches_packaged_entrypoint(monkeypatch, service, env, cmd, node_env):
    monkeypatch.setattr(registry, "ADAPTER_REGISTRY", registry.load_providers("nosana"))
    target = dict(cli._unified_process_specs(env))["nosana-sidecar"]
    queue = Mock()
    previous = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as exited:
        target(queue)
    assert exited.value.code == 23
    assert signal.getsignal(signal.SIGTERM) == previous
    assert queue.put.call_args_list == [
        call(ServiceStarting("nosana-sidecar")), call(ServiceStarted("nosana-sidecar", "Node.js"))
    ]
    subprocess.run.assert_not_called()
    assert service.call_args.args == (cmd,)
    assert service.call_args.kwargs["cwd"] == companion.SERVICE
    child = service.call_args.kwargs["env"]
    assert child["NODE_ENV"] == node_env
    assert child["INTERNAL_API_KEY"] == "internal"
    assert "DATABASE_URL" not in child
    assert child["API_GATEWAY_URL"] == "http://localhost:8000/api"
    assert child["ORCHESTRATOR_URL"] == "http://localhost:8080"
    assert child["DEPIN_SIDECAR_PORT"] == "3000"


def test_remapped_ports_and_explicit_urls(monkeypatch, service):
    monkeypatch.setenv("APP_PORT", "9100")
    monkeypatch.setenv("HTTP_PORT", "18080")
    monkeypatch.setenv("DEPIN_SIDECAR_PORT", "3055")
    env = companion._environment("production")
    assert env["API_GATEWAY_URL"] == "http://localhost:9100/api"
    assert env["ORCHESTRATOR_URL"] == "http://localhost:18080"
    assert env["DEPIN_SIDECAR_PORT"] == "3055"
    monkeypatch.setenv("API_GATEWAY_URL", "http://gw.internal:8000")
    monkeypatch.setenv("ORCHESTRATOR_URL", "http://orch.remote:9000")
    env = companion._environment("production")
    assert env["API_GATEWAY_URL"] == "http://gw.internal:8000"
    assert env["ORCHESTRATOR_URL"] == "http://orch.remote:9000"


def test_missing_assets_never_trigger_runtime_installs(service):
    (companion.SERVICE / "dist/server.js").unlink()
    queue = Mock()
    with pytest.raises(RuntimeError, match="dist/server.js"):
        companion.run(queue)
    assert isinstance(queue.put.call_args.args[0], ServiceFailed)
    subprocess.run.assert_not_called()
    service.assert_not_called()


def test_missing_key_or_runtime_is_actionable(monkeypatch, service):
    monkeypatch.delenv("INTERNAL_API_KEY")
    with pytest.raises(RuntimeError, match="INTERNAL_API_KEY"):
        companion.check()
    monkeypatch.setattr(companion.shutil, "which", lambda cmd: None)
    with pytest.raises(RuntimeError, match="Node.js"):
        companion.check()


def test_missing_node_modules_requires_an_explicit_build(service):
    (companion.SERVICE / "node_modules/express/package.json").unlink()
    with pytest.raises(RuntimeError, match="npm ci --omit=dev"):
        companion.check()
    subprocess.run.assert_not_called()


def test_development_build_uses_lock_without_service_credentials(service):
    companion.build()
    assert [inv.args[0] for inv in subprocess.run.call_args_list] == [
        ["npm", "ci"], ["npm", "run", "build"]
    ]
    for invocation in subprocess.run.call_args_list:
        assert invocation.kwargs["check"]
        assert invocation.kwargs["cwd"] == companion.SERVICE
        assert not {"DATABASE_URL", "INTERNAL_API_KEY"} & invocation.kwargs["env"].keys()


def test_dev_init_on_wheel_skips_dependency_install(service):
    (companion.SERVICE / "src/server.ts").unlink()
    with pytest.raises(RuntimeError, match="source checkout"):
        companion.build()
    subprocess.run.assert_not_called()


def test_shutdown_reaps_even_a_stalled_child(service):
    process = service.return_value
    process.poll.return_value = None
    process.wait.side_effect = [KeyboardInterrupt(), subprocess.TimeoutExpired("node", 10), 0]
    companion.run()
    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    assert process.wait.call_args_list == [call(), call(timeout=10), call()]
