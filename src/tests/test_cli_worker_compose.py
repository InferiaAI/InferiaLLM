import json
from argparse import Namespace

import pytest
import yaml

from cli import worker


@pytest.mark.parametrize("supported", [True, False])
def test_same_host_bundle(monkeypatch, tmp_path, supported):
    def mint(*args, **kwargs):
        assert json.loads(kwargs["body"])["same_host"] is True
        response = {
            "pool_id": "pool",
            "env_snippet": (
                "NODE_NAME=my-gpu-node\nWORKER_ADVERTISE_URL=http://inferia-worker:8080\n"
                "CONTROL_PLANE_URL=http://inferia-app:8000/api\nWORKER_NETWORK=deploy_inferia-net\n"
            ),
        }
        if supported:
            response["same_host"] = True
        return 200, json.dumps(response).encode()

    monkeypatch.setattr(worker, "_http_request", mint)
    args = Namespace(
        pool_id="pool", ttl_hours=1, internal_api_key="secret", org_id="org",
        node_name="gpu", same_host=True, worker_image=None, inference_port=8080, out_dir=tmp_path,
    )
    if not supported:
        with pytest.raises(SystemExit, match="controller"):
            worker._cmd_compose(args)
        assert not (tmp_path / ".env").exists()
        return
    worker._cmd_compose(args)
    env = (tmp_path / ".env").read_text()
    assert "WORKER_NETWORK=deploy_inferia-net\n" in env and "INFERENCE_PORT=" not in env
    assert "NODE_NAME=gpu\n" in env and "WORKER_ADVERTISE_URL=http://inferia-worker:8080\n" in env
    service = yaml.safe_load((tmp_path / "docker-compose.yml").read_text())["services"]["worker"]
    assert service["networks"] == ["platform"] and "ports" not in service


@pytest.mark.parametrize("server, override, expected, policy", [
    (None, None, "inferia-worker:local", "never"),
    ("registry.internal/team/worker:v1", None, "registry.internal/team/worker:v1", "missing"),
    ("registry.internal/team/worker:v1", "inferia-worker:local", "inferia-worker:local", "never"),
    (None, "registry.internal:5000/worker:v2", "registry.internal:5000/worker:v2", "missing"),
])
def test_worker_bundle_image(monkeypatch, capsys, tmp_path, server, override, expected, policy):
    data = {
        "pool_id": "pool",
        "worker_image": server,
        "env_snippet": "NODE_NAME=\nWORKER_ADVERTISE_URL=\nINFERIA_WORKER_IMAGE=old\n",
    }
    monkeypatch.setattr(worker, "_http_request", lambda *a, **kw: (200, json.dumps(data).encode()))
    args = Namespace(
        pool_id="pool", ttl_hours=1, internal_api_key="secret", org_id="org",
        node_name="gpu", advertise_url="https://gpu.example.com", worker_image=override,
        inference_port=8080, out_dir=tmp_path,
    )
    worker._cmd_compose(args)
    env = (tmp_path / ".env").read_text()
    assert env.count("INFERIA_WORKER_IMAGE=") == 1
    assert f"INFERIA_WORKER_IMAGE={expected}\n" in env
    assert f"pull_policy: {policy}\n" in (tmp_path / "docker-compose.yml").read_text()
    assert ("docker build -t inferia-worker:local apps/worker" in capsys.readouterr().out) == (policy == "never")
