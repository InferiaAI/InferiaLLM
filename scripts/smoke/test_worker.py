"""Offline checks for the disposable worker setup probe."""

import time
from uuid import uuid4

import httpx
import pytest

from common.worker_compose import compose_template
from orchestration.api.admin_workers import _render_env_snippet
from orchestration.recipes.approved import for_pool
from providers.worker.worker_adapter import WorkerAdapter
from scripts.smoke.worker import _check_recipes, _check_setup, check_worker
from scripts.smoke.worker_process import REVISION, _deploy, _valid_launch, check_process


@pytest.mark.parametrize("status", [200, 503])
def test_worker_recipe_restores_lab_catalog(tmp_path, monkeypatch, status):
    catalog = tmp_path / "approved.json"
    original = b'{"version": 1, "recipes": []}\n'
    catalog.write_bytes(original)
    monkeypatch.setenv("INFERIA_DEPLOYMENT_RECIPES_FILE", str(catalog))
    pool_id = uuid4()

    def respond(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v1/deployment/recipes"
        assert request.url.params["pool_id"] == str(pool_id)
        pool = {"provider": "on_prem", "gpu_count": 4}
        recipes = for_pool(pool_id, pool, WorkerAdapter)
        return httpx.Response(status, json={"recipes": [r.public() for r in recipes]})

    with httpx.Client(
        base_url="http://127.0.0.1/api", transport=httpx.MockTransport(respond)
    ) as client:
        if status == 200:
            _check_recipes(catalog, client, str(pool_id))
        else:
            with pytest.raises(SystemExit, match="503"):
                _check_recipes(catalog, client, str(pool_id))
    assert catalog.read_bytes() == original


def test_setup_validates_actual_templates_without_leaking_credentials(capsys):
    url = "http://127.0.0.1:8000/api"
    pool_id = str(uuid4())
    data = dict(
        control_plane_url=url,
        pool_id=pool_id,
        bootstrap_token="fake-bootstrap-credential",
        inference_token="fake-inference-credential",
    )
    snippet = _render_env_snippet(**data, ttl_hours=1)
    data.update(
        env_snippet=snippet
        + "INFERIA_WORKER_IMAGE=inferia-worker:local\nINFERENCE_PORT=8080\n",
        compose_snippet=compose_template(),
        expires_at=time.time() + 3600,
        worker_image="inferia-worker:local",
    )
    _check_setup(data, pool_id, url)
    for change in [
        {"worker_image": "other:latest"},
        {"env_snippet": data["env_snippet"].replace(url, "http://localhost")},
        {"inference_token": "fake-mismatched-credential"},
        {"compose_snippet": "bad: [fake-private-key"},
        {"compose_snippet": compose_template().replace("never", "always")},
    ]:
        with pytest.raises(SystemExit) as error:
            _check_setup({**data, **change}, pool_id, url)
        assert "fake-" not in str(error.value)
    assert capsys.readouterr() == ("", "")


def test_worker_probe_refuses_non_lab_before_any_requests(tmp_path):
    def unexpected(request):
        pytest.fail("Unexpected HTTP request")

    with httpx.Client(
        base_url="https://example.com/api", transport=httpx.MockTransport(unexpected)
    ) as client:
        with pytest.raises(SystemExit, match="disposable"):
            check_worker(client, {"APP_PORT": "8000"}, tmp_path)
        with pytest.raises(SystemExit, match="disposable"):
            check_process(client, {"APP_PORT": "8000"}, tmp_path, "worker", 1)


def test_native_launch_requires_two_devices_a_private_binding_and_pinned_weights():
    devices = {"DeviceIDs": ["0", "1"]}
    binding = {"HostIp": "127.0.0.1", "HostPort": "19000"}
    spec = {
        "Cmd": ["lab-model", "--revision", REVISION, "--tensor-parallel-size", "2"],
        "HostConfig": {
            "DeviceRequests": [devices],
            "PortBindings": {"8000/tcp": [binding]},
        },
    }
    assert _valid_launch(spec)
    assert not _valid_launch({**spec, "Cmd": ["lab-model"]})
    assert not _valid_launch({**spec, "Cmd": [*spec["Cmd"][:-1], "1"]})
    binding["HostIp"] = "0.0.0.0"
    assert not _valid_launch(spec)
    binding["HostIp"] = "127.0.0.1"
    devices["DeviceIDs"] = ["0"]
    assert not _valid_launch(spec)


def test_native_probe_restores_catalog_when_deployment_fails(tmp_path):
    catalog = tmp_path / "approved.json"
    original = b'{"version":1,"recipes":[]}\n'
    catalog.write_bytes(original)

    def respond(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"recipes": [{"id": "worker-echo", "digest": "0" * 64}]}
            )
        assert request.url.path == "/api/v1/deployment/deploy-recipe"
        return httpx.Response(409)

    with httpx.Client(
        base_url="http://127.0.0.1/api", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(SystemExit, match="409"):
            _deploy(client, None, catalog, str(uuid4()))
    assert catalog.read_bytes() == original
