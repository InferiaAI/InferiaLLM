"""Exercise a native worker with simulated GPUs and an offline model fixture."""

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx

from scripts.smoke.lab import HOST, reconcile, service, wait_for
from scripts.smoke.simulator import api
from scripts.smoke.worker import _check_setup, check_directory

REVISION = "a" * 40
MESSAGE = "worker route check"
MODEL_PORT = 19000  # The worker's first host binding on an empty machine.


def _valid_launch(spec):
    try:
        host = spec["HostConfig"]
        cmd = spec["Cmd"]
        return (
            host["DeviceRequests"][0]["DeviceIDs"] == ["0", "1"]
            and host["PortBindings"]["8000/tcp"]
            == [{"HostIp": HOST, "HostPort": str(MODEL_PORT)}]
            and cmd[0] == "lab-model"
            and cmd[cmd.index("--revision") + 1] == REVISION
            and cmd[cmd.index("--tensor-parallel-size") + 1] == "2"
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return False


class _Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data=b"", status=200):
        self.send_response(status)
        self.send_header("API-Version", "1.43")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


class _DockerStub(_Stub):
    """Accept one local vLLM container. Never start Docker or fetch images."""

    def do_GET(self):
        path = urlsplit(self.path).path.removeprefix("/v1.43")
        if path == "/_ping":
            data = b"OK"
        elif path == "/containers/json":
            data = b'[{"Id":"fixture"}]' if self.server.container else b"[]"
        elif path == "/containers/fixture/json" and self.server.container:
            data = json.dumps(self.server.container).encode()
        elif path == "/networks":
            data = b'[{"Name":"inferia-models"}]'
        elif path.startswith("/images/") and path.endswith("/json"):
            data = b'{"Id":"fixture"}'
        else:
            # A native process, unlike a container, has no Docker self-inspect.
            self.send_error(404)
            return
        self.reply(data)

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path.removeprefix("/v1.43")
        if path == "/containers/create":
            spec = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.server.container or not _valid_launch(spec):
                return self.send_error(400)
            # Return the real ownership labels and bindings on rediscovery.
            # Avoid retaining the engine environment or model credentials.
            self.server.container = {
                "Id": "fixture",
                "Name": parse_qs(urlsplit(self.path).query)["name"][0],
                "Config": {"Image": spec["Image"], "Labels": spec["Labels"]},
                "HostConfig": {"PortBindings": spec["HostConfig"]["PortBindings"]},
                "State": {"Running": False, "Status": "created"},
            }
            self.server.events.append("create")
            self.reply(b'{"Id":"fixture"}', 201)
        elif self.server.container and path in (
            "/containers/fixture/start",
            "/containers/fixture/stop",
        ):
            action = path.rsplit("/", 1)[1]
            self.server.container["State"] = {
                "Running": action == "start",
                "Status": "running" if action == "start" else "exited",
            }
            self.server.events.append(action)
            self.reply(status=204)
        else:
            self.send_error(404)

    def do_DELETE(self):
        if urlsplit(self.path).path.removeprefix("/v1.43") != "/containers/fixture":
            return self.send_error(404)
        self.server.container = None
        self.server.events.append("remove")
        self.reply(status=204)


class _ModelStub(_Stub):
    """Serve the worker's readiness probe and forward only the lab probe to llm-d."""

    def do_GET(self):
        if self.path == "/health":
            self.reply(b"{}")
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] != "lab-model" or body["messages"][-1]["content"] != MESSAGE:
            return self.send_error(400)
        response = httpx.post(
            f"http://{HOST}:58180/v1/chat/completions", json=body, trust_env=False
        )
        self.server.events.append("chat")
        self.reply(response.content, response.status_code)


@contextmanager
def _serve(handler, events, port=0):
    try:
        server = ThreadingHTTPServer((HOST, port), handler)
    except OSError as exc:
        raise SystemExit(
            f"Worker lab needs a free loopback port {port}: {exc}"
        ) from exc
    with server:
        server.events = events
        server.container = None
        thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield f"tcp://{HOST}:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def _stage_model(client, worker, path):
    # Only the manifest and revision are consumed. llm-d never loads the files.
    staged = path / "models/import/fixture"
    staged.mkdir(parents=True)
    metadata = staged / ".cache/huggingface/download"
    metadata.mkdir(parents=True)
    for name in ("config.json", "model.safetensors"):
        (staged / name).write_text("{}")
        (metadata / (name + ".metadata")).write_text(REVISION + "\n")
    api(
        client,
        "POST",
        "/v1/models/import",
        json={"from": "fixture", "model_id": "lab-model", "revision": REVISION},
    )
    wait_for(
        worker,
        lambda: any(
            row["model_id"] == "lab-model"
            and row["revision"] == REVISION
            and row["status"] == "cached"
            and row["pinned"]
            for row in api(client, "GET", "/v1/models")["models"]
        ),
    )


def _deploy(client, worker, file, pool_id):
    original = file.read_bytes()
    catalog = json.loads(original)
    catalog["recipes"].append(
        {
            "id": "worker-echo",
            "name": "Two GPU echo",
            "pool_id": pool_id,
            "model": "lab-model",
            "provider": "worker",
            "engine": "vllm",
            "gpu_per_replica": 2,
            "revision": REVISION,
        }
    )
    try:
        file.write_text(json.dumps(catalog))
        (reviewed,) = api(
            client, "GET", "/v1/deployment/recipes", params={"pool_id": pool_id}
        )["recipes"]
        deployment = api(
            client,
            "POST",
            "/v1/deployment/deploy-recipe",
            json={
                "model_name": "worker-echo",
                "pool_id": pool_id,
                "recipe_id": reviewed["id"],
                "digest": reviewed["digest"],
            },
        )["deployment_id"]
    finally:
        file.write_bytes(original)

    def running():
        status = api(client, "GET", f"/v1/deployment/status/{deployment}")
        if status["state"] == "FAILED":
            raise SystemExit("Deployment failed on the simulated GPU host")
        return status["state"] == "RUNNING"

    wait_for(worker, running)
    return deployment


def _check_chat(client, key, *, revoked=False):
    response = client.post(
        str(client.base_url.join("/inf/v1/chat/completions")),
        headers={"Authorization": "Bearer " + key["secret_key"]},
        json={
            "model": "worker-echo",
            "max_tokens": 32,
            "messages": [{"role": "user", "content": MESSAGE}],
        },
    )
    if revoked:
        if response.status_code not in (401, 403):
            raise SystemExit("A revoked key must be denied immediately on the same gateway")
        return
    response.raise_for_status()
    if response.json()["choices"][0]["message"]["content"].strip() != MESSAGE:
        raise SystemExit("Worker did not return the expected echo")


def _run(client, binary, directory, inventory, setup):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        address = f"{HOST}:{sock.getsockname()[1]}"
    origin = f"http://{address}"
    token = Path(directory) / "token"
    # Allow-list the child environment. Avoid host Docker, proxies, credentials,
    # GPU utilities on PATH and cloud metadata probes, even on a cloud runner.
    events = []
    with _serve(_DockerStub, events) as docker, _serve(_ModelStub, events, MODEL_PORT):
        settings = {
            "HOME": directory,
            "PATH": directory,
            "DOCKER_HOST": docker,
            "INFERIA_RUNTIME_ENV": "unknown",
            "CONTROL_PLANE_URL": setup["control_plane_url"],
            "POOL_ID": setup["pool_id"],
            "BOOTSTRAP_TOKEN": setup["bootstrap_token"],
            "INFERENCE_TOKEN": setup["inference_token"],
            "TOKEN_FILE": str(token),
            "NODE_NAME": "preview-native",
            "WORKER_LISTEN_ADDR": address,
            "WORKER_ADVERTISE_URL": origin,
            "HEARTBEAT_INTERVAL_SECONDS": "1",
            "INFERIA_ENGINE_PULL_POLICY": "never",
        }
        smi = Path(directory) / "nvidia-smi"
        smi.write_text("#!/bin/sh\n" + "echo 'NVIDIA A100, 81920, 0, 0'\n" * 2)
        smi.chmod(0o700)
        print("Checking simulated GPUs.")
        subprocess.run(
            [str(binary), "check-gpu"],
            env={"PATH": directory},
            cwd=directory,
            check=True,
            timeout=10,
        )

        def start():
            return service(
                [str(binary)],
                cwd=directory,
                env=settings,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        with httpx.Client(base_url=origin, timeout=1, trust_env=False) as probe:

            def online(loaded):
                if probe.get("/readyz").status_code != 200:
                    return False
                workers = api(client, "GET", inventory)["workers"]
                return (
                    len(workers) == 1
                    and workers[0]["connected"]
                    and workers[0]["state"] == "ready"
                    and workers[0]["node_name"] == settings["NODE_NAME"]
                    and workers[0]["advertise_url"] == origin
                    and workers[0]["last_heartbeat"]
                    and "cpu_pct" in workers[0]["used"]
                    and workers[0]["allocatable"]["gpu"] == "2"
                    and workers[0]["last_reported_gpus"]
                    == [
                        {"index": i, "name": "NVIDIA A100", "mem_total_mib": 81920}
                        for i in (0, 1)
                    ]
                    and workers[0]["loaded_models"] == loaded
                )

            with start() as worker:
                wait_for(worker, lambda: online([]))
                check_directory(
                    client,
                    api(client, "GET", "/auth/me")["org_id"],
                    setup["pool_id"],
                    registered=1,
                    connected=1,
                )
                if not token.stat().st_size or token.stat().st_mode & 0o077:
                    raise SystemExit("Worker credential storage failed")
                headers = {"Authorization": "Bearer " + settings["INFERENCE_TOKEN"]}
                for route in ("/v1/logs", "/v1/shell"):
                    if probe.get(route, headers=headers).status_code != 404:
                        raise SystemExit("Direct worker admin route was not disabled")
                path = Path(directory).parent
                _stage_model(client, worker, path)
                deployment = _deploy(
                    client, worker, path / "approved.json", setup["pool_id"]
                )
                key = api(
                    client,
                    "POST",
                    "/management/api-keys",
                    json={"name": "worker-echo", "deployment_id": deployment},
                )
                _check_chat(client, key)
            # Only the saved worker credential and original container survive.
            del settings["BOOTSTRAP_TOKEN"]
            with start() as worker:
                wait_for(worker, lambda: online([deployment]))
                _check_chat(client, key)
                client.delete(f"/management/api-keys/{key['id']}").raise_for_status()
                _check_chat(client, key, revoked=True)
                api(
                    client,
                    "POST",
                    "/v1/deployment/terminate",
                    json={"deployment_id": deployment},
                )
            if events != ["create", "start", "chat", "chat", "stop", "remove"]:
                raise SystemExit(f"Unexpected worker lifecycle: {events}")
            return deployment


def check_process(client, env, path, binary, expected_requests):
    """Run the supplied local Go worker without access to the host daemon."""
    gateway = f"http://{HOST}:{int(env['APP_PORT'])}/api"
    if (
        str(client.base_url).rstrip("/") != gateway
        or env.get("API_GATEWAY_URL") != gateway
        or env.get("HOME") != str(path)
        or env.get("INFERIA_MODEL_EGRESS") != "false"
        or env.get("INFERIA_MODEL_CACHE_DIR") != str(path / "models")
        or env.get("INFERIA_DEPLOYMENT_RECIPES_FILE") != str(path / "approved.json")
        or not path.name.startswith("inferia-lab-")
        or path.is_symlink()
        or not (path / "approved.json").is_file()
        or (path / "approved.json").is_symlink()
        or not (path / "models/import").resolve().is_relative_to(path)
    ):
        raise SystemExit("Expected the disposable loopback lab")
    binary = Path(binary).resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit("INFERIA_LAB_WORKER_BINARY must be an executable worker")

    pool = api(
        client,
        "POST",
        "/v1/deployment/createpool",
        json={
            "pool_name": "preview-native",
            "owner_type": "organization",
            "owner_id": api(client, "GET", "/auth/me")["org_id"],
            "provider": "on_prem",
            "provider_pool_id": "worker:preview-native",
            "metadata": {"agent_kind": "worker"},
            "is_dedicated": False,
            "scheduling_policy_json": "{}",
            "max_nodes": 1,
            "gpu_count": 2,
            "allowed_gpu_types": ["any"],
            "max_cost_per_hour": 0,
        },
    )
    pool_id = pool["pool_id"]
    inventory = f"/v1/admin/workers/pool/{pool_id}"
    setup = api(
        client,
        "POST",
        "/v1/admin/workers/tokens",
        json={"pool_id": pool_id, "ttl_hours": 1},
    )
    _check_setup(setup, pool_id, gateway)
    with TemporaryDirectory(dir=path) as directory:
        deployment = _run(client, binary, directory, inventory, setup)
    # Permanent deletion erases per-request logs, while daily usage survives.
    asyncio.run(reconcile(env, expected_requests))
    client.delete(f"/v1/deployment/delete/{deployment}").raise_for_status()
    (node,) = api(client, "GET", inventory)["workers"]
    if node["node_name"] != "preview-native":
        raise SystemExit("Unexpected worker in the native test pool")
    client.delete(f"/v1/admin/workers/{node['node_id']}").raise_for_status()
    client.delete(f"/v1/deployment/pool/{pool_id}").raise_for_status()
    print(
        "Verified two simulated GPUs, offline import, chat before and after worker restart, and removal."
    )
