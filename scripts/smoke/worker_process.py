"""Opt-in native worker handshake check for a disposable --check-preview lab."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

import httpx

from scripts.smoke.lab import HOST, service, wait_for
from scripts.smoke.simulator import api
from scripts.smoke.worker import _check_setup, check_directory


class _DockerStub(BaseHTTPRequestHandler):
    """Only the read-only Docker calls made during worker startup."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path.removeprefix("/v1.43")
        if path == "/_ping":
            data = b"OK"
        elif path == "/containers/json":
            # A fresh host has no owned model containers to recover.
            data = b"[]"
        elif path == "/networks":
            data = b'[{"Name":"inferia-models"}]'
        else:
            # A native process, unlike a container, has no Docker self-inspect.
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("API-Version", "1.43")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_HEAD = do_GET


@contextmanager
def _docker_stub():
    with ThreadingHTTPServer((HOST, 0), _DockerStub) as server:
        thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield f"tcp://{HOST}:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def _run(client, binary, directory, inventory, setup):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        address = f"{HOST}:{sock.getsockname()[1]}"
    origin = f"http://{address}"
    token = Path(directory) / "token"
    # Allow-list the child environment. Avoid host Docker, proxies, credentials,
    # GPU utilities on PATH and cloud metadata probes, even on a cloud runner.
    with _docker_stub() as docker:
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
        }
        with (
            service(
                [str(binary)],
                cwd=directory,
                env=settings,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as worker,
            httpx.Client(base_url=origin, timeout=1, trust_env=False) as probe,
        ):

            def online():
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
                    and workers[0]["loaded_models"] == []
                )

            wait_for(worker, online)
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


def check_process(client, env, path, binary):
    """Run the supplied local Go worker without a daemon or model deployment."""
    gateway = f"http://{HOST}:{int(env['APP_PORT'])}/api"
    if (
        str(client.base_url).rstrip("/") != gateway
        or env.get("API_GATEWAY_URL") != gateway
        or env.get("HOME") != str(path)
        or not path.name.startswith("inferia-lab-")
        or path.is_symlink()
        or not (path / "approved.json").is_file()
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
            "gpu_count": 0,
            "allowed_gpu_types": ["any"],
            "max_cost_per_hour": 0,
        },
    )
    pool_id = pool["pool_id"]
    inventory = f"/v1/admin/workers/pool/{pool_id}"
    try:
        setup = api(
            client,
            "POST",
            "/v1/admin/workers/tokens",
            json={"pool_id": pool_id, "ttl_hours": 1},
        )
        _check_setup(setup, pool_id, gateway)
        with TemporaryDirectory(dir=path) as directory:
            _run(client, binary, directory, inventory, setup)
    finally:
        for node in api(client, "GET", inventory)["workers"]:
            if node["node_name"] != "preview-native":
                raise SystemExit("Unexpected worker in the native test pool")
            client.delete(f"/v1/admin/workers/{node['node_id']}").raise_for_status()
        client.delete(f"/v1/deployment/pool/{pool_id}").raise_for_status()
    print(
        "Verified native worker registration, heartbeat, readiness and removal with a Docker stub."
    )
