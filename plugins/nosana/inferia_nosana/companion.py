"""Build and supervise the optional Nosana service."""

import os
import shutil
import signal
import subprocess
from pathlib import Path

from common.service_ports import (
    DEFAULT_DEPIN_SIDECAR_PORT,
    depin_sidecar_port,
    orchestration_http_url,
)
from orchestration.provisioning.engine.base import ProviderCompanion
from startup_events import ServiceFailed, ServiceStarted, ServiceStarting


SERVICE = Path(__file__).resolve().parent / "service"
NAME = "nosana-sidecar"
_TOOLS = {
    "PATH", "HOME", "TMPDIR", "LANG", "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
}
_RUNTIME = _TOOLS | {
    "INTERNAL_API_KEY", "DEPLOYMENT_START_TIMEOUT_MS", "NOSANA_API_URL",
    "NOSANA_CLIENT_MANAGER_URL", "NOSANA_INGRESS_DOMAIN", "SOLANA_RPC_URL",
}


def build() -> None:
    """Install locked dependencies and compile from a development checkout."""
    sources = ("package-lock.json", "tsconfig.json", "src/server.ts")
    if not all((SERVICE / name).is_file() for name in sources):
        raise RuntimeError("Nosana build requires the plugin source checkout")
    if not shutil.which("npm"):
        raise RuntimeError("Install Node.js and npm to build the Nosana service")
    env = {k: v for k, v in os.environ.items() if k in _TOOLS}
    subprocess.run(["npm", "ci"], cwd=SERVICE, env=env, check=True)
    subprocess.run(["npm", "run", "build"], cwd=SERVICE, env=env, check=True)


def check(env: str = "production") -> None:
    """Fail before spawning the control plane if the selected runtime is absent."""
    if not shutil.which("node"):
        raise RuntimeError("Nosana requires the Node.js runtime")
    if env == "dev":
        files = ("node_modules/ts-node/dist/bin.js", "src/server.ts")
        remedy = "run inferiallm init --env dev from a development checkout"
    else:
        files = ("dist/server.js",)
        remedy = "rebuild the image with the Nosana service"
    for file in files:
        if not (SERVICE / file).is_file():
            raise RuntimeError(f"Nosana service is missing {file}. Please {remedy}.")
    if not (SERVICE / "node_modules/express/package.json").is_file():
        raise RuntimeError(
            f"Missing Nosana dependencies. Run npm ci --omit=dev in {SERVICE} "
            "when building the production image, or inferiallm init --env dev for development."
        )
    if not os.environ.get("INTERNAL_API_KEY", "").strip():
        raise RuntimeError("Set INTERNAL_API_KEY before starting the Nosana service")


def _environment(env: str) -> dict[str, str]:
    # Only the gateway credential and provider-specific settings belong in Node.
    values = {k: v for k, v in os.environ.items() if k in _RUNTIME}
    values["NODE_ENV"] = "development" if env == "dev" else "production"
    values["API_GATEWAY_URL"] = (
        os.getenv("API_GATEWAY_URL") or f"http://localhost:{os.getenv('APP_PORT', '8000')}/api"
    )
    values["ORCHESTRATOR_URL"] = os.getenv("ORCHESTRATOR_URL") or orchestration_http_url()
    values["DEPIN_SIDECAR_PORT"] = depin_sidecar_port()
    return values


def run(queue=None, env: str = "production") -> None:
    """Wait for Node, forwarding shutdown and preserving unexpected exit codes."""
    if queue is not None:
        queue.put(ServiceStarting(NAME))
    cmd = ["node", "dist/server.js"]
    if env == "dev":
        cmd = ["node", "node_modules/ts-node/dist/bin.js", "src/server.ts"]
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        check(env)
        process = subprocess.Popen(cmd, cwd=SERVICE, env=_environment(env))
        try:
            if queue is not None:
                queue.put(ServiceStarted(NAME, "Node.js"))
            raise SystemExit(process.wait())
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        if queue is not None:
            queue.put(ServiceFailed(NAME, str(exc)))
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)


COMPANION = ProviderCompanion(
    run=run,
    check=check,
    build=build,
    ports=(("DEPIN_SIDECAR_PORT", DEFAULT_DEPIN_SIDECAR_PORT),),
)
