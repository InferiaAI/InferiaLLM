"""Exercise the worker control plane in a disposable --check-preview lab only."""

import json
import time

import yaml

from scripts.smoke.simulator import api


def _check_recipes(file, client, pool_id):
    original = file.read_bytes()
    catalog = json.loads(original)
    recipe = {
        "id": "worker-probe",
        "name": "Four GPU probe",
        "provider": "worker",
        "pool_id": pool_id,
        "model": "lab/fixture",
        "engine": "vllm",
        "source": "weights",
        "revision": "a" * 40,
        "gpu_per_replica": 4,
    }
    catalog["recipes"].extend([recipe, dict(recipe, id="oversized", gpu_per_replica=5)])
    try:
        file.write_text(json.dumps(catalog))
        listed = api(
            client, "GET", "/v1/deployment/recipes", params={"pool_id": pool_id}
        )["recipes"]
    finally:
        file.write_bytes(original)
    if (
        len(listed) != 1
        or listed[0]["id"] != recipe["id"]
        or listed[0]["gpu_per_replica"] != 4
        or len(listed[0]["digest"]) != 64
    ):
        raise SystemExit("Expected only the approved four-GPU worker recipe")


def _check_setup(data, pool_id, url):
    # Keep credentials in memory. Never print YAML parser diagnostics or responses.
    try:
        values = dict(
            line.split("=", 1)
            for line in data["env_snippet"].splitlines()
            if line and not line.startswith("#")
        )
        compose = yaml.safe_load(data["compose_snippet"])
        worker = compose["services"]["worker"]
        expected = {
            "CONTROL_PLANE_URL": url,
            "POOL_ID": pool_id,
            "BOOTSTRAP_TOKEN": data["bootstrap_token"],
            "INFERENCE_TOKEN": data["inference_token"],
            "NODE_NAME": "my-gpu-node",
            "WORKER_ADVERTISE_URL": "http://inferia-worker:8080",
        }
        if not (
            data["pool_id"] == pool_id
            and data["control_plane_url"] == url
            and data["expires_at"] > time.time()
            and len(data["bootstrap_token"]) >= 10
            and len(data["inference_token"]) >= 16
            and data["bootstrap_token"] != data["inference_token"]
            and expected.items() <= values.items()
            and values["INFERIA_WORKER_IMAGE"]
            == data["worker_image"]
            == "inferia-worker:local"
            and values["INFERENCE_PORT"] == "8080"
        ):
            raise SystemExit("Worker .env or credentials differ from the preview site")
        if not (
            worker["image"] == "${INFERIA_WORKER_IMAGE}"
            and worker["pull_policy"] == "never"
            and all(worker["environment"][key] == "${" + key + "}" for key in expected)
            and "${INFERENCE_PORT}:8080" in worker["ports"]
            and "worker-state:/var/lib/inferia-worker" in worker["volumes"]
            and "worker-state" in compose["volumes"]
            and "gpu"
            in worker["deploy"]["resources"]["reservations"]["devices"][0][
                "capabilities"
            ]
        ):
            raise SystemExit("Worker Compose wiring differs from the setup files")
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        yaml.YAMLError,
    ):
        raise SystemExit("Malformed worker setup files") from None


def check_directory(client, org, pool_id, *, registered, connected):
    pools = api(client, "GET", f"/v1/deployment/listPools/{org}")["pools"]
    pool = next(row for row in pools if row["pool_id"] == pool_id)
    if (
        not pool.get("uses_worker_registration")
        or "worker_ids" in pool
        or pool.get("worker_count") != registered
        or pool.get("connected_workers") != connected
        or pool.get("deployment_count") != 0
    ):
        raise SystemExit("Pool directory does not match worker connections")


def check_worker(client, env, path):
    url = f"http://127.0.0.1:{env['APP_PORT']}/api"
    file = path / "approved.json"
    if (
        str(client.base_url).rstrip("/") != url
        or not path.name.startswith("inferia-lab-")
        or env["HOME"] != str(path)
        or env["INFERIA_DEPLOYMENT_RECIPES_FILE"] != str(file)
        or file.is_symlink()
    ):
        raise SystemExit("Expected the disposable loopback lab")
    org = api(client, "GET", "/auth/me")["org_id"]
    pool = api(
        client,
        "POST",
        "/v1/deployment/createpool",
        json={
            "pool_name": "preview-worker",
            "owner_type": "organization",
            "owner_id": org,
            "provider": "on_prem",
            "is_dedicated": False,
            "scheduling_policy_json": '{"strategy":"best_fit"}',
            "max_nodes": 1,
            "gpu_count": 4,
            "allowed_gpu_types": ["any"],
            "max_cost_per_hour": 0,
            "provider_pool_id": "worker:preview-worker",
            "metadata": {"agent_kind": "worker"},
        },
    )
    pool_id = pool["pool_id"]
    state = api(client, "GET", f"/v1/deployment/pool/{pool_id}")
    if not (
        state["provider"] == "on_prem"
        and state["owner_id"] == org
        and state["gpu_count"] == 4
        and state["max_nodes"] == 1
        and state["is_active"]
        and state["lifecycle_state"] == "running"
    ):
        raise SystemExit("Worker pool constraints or ownership were lost")
    _check_recipes(file, client, pool_id)
    check_directory(client, org, pool_id, registered=0, connected=0)
    inventory = f"/v1/admin/workers/pool/{pool_id}"
    if api(client, "GET", inventory)["workers"] != []:
        raise SystemExit("New worker pool should have empty inventory")
    setup = api(
        client,
        "POST",
        "/v1/admin/workers/tokens",
        json={"pool_id": pool_id, "ttl_hours": 1},
    )
    _check_setup(setup, pool_id, url)

    # Emulate registration only. No worker channel, GPU host or deployment.
    token = setup["bootstrap_token"]
    register = "/v1/workers/register"
    headers = {"Authorization": "Bearer " + token}
    body = {
        "pool_id": pool_id,
        "node_name": "preview-node",
        "advertise_url": "http://127.0.0.1:8080",
        "allocatable": {"gpu": "4", "memory_gb": "128", "cpu": "32"},
        "bootstrap_token": token,
    }
    node = api(client, "POST", register, headers=headers, json=body)
    check_directory(client, org, pool_id, registered=1, connected=0)
    if client.post(register, headers=headers, json=body).status_code != 401:
        raise SystemExit("Expected single-use worker registration")
    workers = api(client, "GET", inventory)["workers"]
    if not (
        node["worker_jwt"]
        and len(workers) == 1
        and workers[0]["node_id"] == node["node_id"]
        and workers[0]["state"] == "provisioning"
        and workers[0]["connected"] is False
        and workers[0]["allocatable"] == body["allocatable"]
    ):
        raise SystemExit("Incorrect inventory after simulated worker registration")
    print(
        "Verified worker pool, recipe filtering, setup files and simulated registration."
    )
