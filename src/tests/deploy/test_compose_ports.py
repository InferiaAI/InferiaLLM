import os
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

REPO = os.environ.get("INFERIA_REPO") or str(Path(__file__).resolve().parents[3])
COMPOSE = os.path.join(REPO, "docker-compose.yml")


def _service(name):
    with open(COMPOSE) as f:
        data = yaml.safe_load(f)
    return data["services"][name]


def _app_service():
    return _service("app")


def test_app_publishes_app_port_and_no_legacy_ports():
    ports = [str(p) for p in _app_service().get("ports", [])]
    text = "\n".join(ports)
    assert "APP_PORT" in text, f"app must publish APP_PORT, got {ports}"
    for legacy in (
        "DASHBOARD_PORT",
        "FILTRATION_GATEWAY_PORT",
        "INFERENCE_GATEWAY_PORT",
    ):
        assert legacy not in text, f"{legacy} replaced by APP_PORT"


def test_envoy_does_not_publish_its_admin_port():
    ports = [str(p) for p in _service("front-envoy").get("ports", [])]
    assert not any("9901" in p for p in ports), f"envoy admin published: {ports}"


def test_orchestration_port_is_published_to_the_host_only():
    ports = _app_service()["ports"]
    assert len(ports) == 2
    assert {
        "host_ip": "127.0.0.1",
        "published": "${HTTP_PORT:-8080}",
        "target": "${HTTP_PORT:-8080}",
    } in ports
    assert {
        "host_ip": "${APP_BIND_ADDRESS:-127.0.0.1}",
        "published": "${APP_PORT:-8000}",
        "target": "${APP_PORT:-8000}",
    } in ports


@pytest.mark.parametrize("status", [200, 302, 503])
def test_readiness_probe_uses_internal_listener_and_rejects_redirects(
    monkeypatch, status
):
    mode, interpreter, flag, probe = _app_service()["healthcheck"]["test"]
    assert (mode, interpreter, flag) == ("CMD", "python", "-c")
    connection = Mock()
    connection.return_value.getresponse.return_value.status = status
    monkeypatch.setenv("APP_PORT", "18000")
    monkeypatch.setattr("http.client.HTTPConnection", connection)
    with pytest.raises(SystemExit) as result:
        exec(probe, {})
    connection.assert_called_once_with("127.0.0.1", 18000, timeout=4)
    connection.return_value.request.assert_called_once_with("GET", "/readyz")
    assert result.value.code == (0 if status == 200 else 1)


def test_stateful_services_are_private_and_redis_streams_are_persistent():
    redis = _service("redis")
    assert not _service("postgres").get("ports")
    assert not redis.get("ports")
    assert "redisdata:/data" in redis["volumes"]
    assert redis["command"] == [
        "redis-server",
        "--appendonly",
        "yes",
        "--appendfsync",
        "everysec",
    ]
    assert _app_service()["stop_grace_period"] == "${APP_STOP_GRACE_PERIOD:-120s}"


def test_app_does_not_hardcode_mirror_base():
    env = _app_service().get("environment", [])
    # environment may be a list ("K=V") or a dict; normalize to text and assert
    # no hardcoded wlan0.in mirror base remains.
    text = (
        "\n".join(env)
        if isinstance(env, list)
        else "\n".join(f"{k}={v}" for k, v in (env or {}).items())
    )
    assert "inferiallm.wlan0.in" not in text, (
        "remove the hardcoded INFERIA_MODEL_MIRROR_BASE override"
    )
    # mirror base must pass through from .env (a ${INFERIA_MODEL_MIRROR_BASE...} ref) or be absent
    assert "INFERIA_MODEL_MIRROR_BASE=https://" not in text


def test_app_passes_app_port():
    env = _app_service().get("environment", [])
    text = (
        "\n".join(env)
        if isinstance(env, list)
        else "\n".join(f"{k}={v}" for k, v in (env or {}).items())
    )
    assert "APP_PORT" in text
