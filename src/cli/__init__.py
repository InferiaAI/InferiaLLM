import argparse
import sys
import signal
from multiprocessing.connection import wait
import os
import shutil
import subprocess
import multiprocessing
import traceback
from startup_ui import StartupUI
from dotenv import load_dotenv, find_dotenv
from common.service_ports import orchestration_http_url, depin_sidecar_port


def _load_env():
    """
    Load environment variables for local/dev usage.
    In Docker / K8s, env vars are injected externally.
    """
    # Use find_dotenv to locate .env in parent directories if not in CWD
    load_dotenv(find_dotenv(), override=False)


def run_api_gateway_service(queue=None):
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed

    try:
        if queue:
            queue.put(ServiceStarting("API Gateway Service"))
        from api_gateway.main import start_api

        if queue:
            queue.put(
                ServiceStarted("API Gateway Service", detail="Listening on port 8000")
            )
        start_api()
    except Exception as e:
        print(f"[FATAL] API Gateway Service failed to start: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if queue:
            queue.put(ServiceFailed("API Gateway Service", error=str(e)))


def run_inference_service(queue=None):
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed

    try:
        if queue:
            queue.put(ServiceStarting("Inference Service"))
        from inference.main import start_api

        if queue:
            queue.put(
                ServiceStarted("Inference Service", detail="Listening on port 8001")
            )
        start_api()
    except Exception as e:
        print(f"[FATAL] Inference Service failed to start: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if queue:
            queue.put(ServiceFailed("Inference Service", error=str(e)))


def run_orchestration_service(queue=None):
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed

    try:
        if queue:
            queue.put(ServiceStarting("Orchestration Service"))
        from orchestration.main import start_api

        if queue:
            queue.put(
                ServiceStarted("Orchestration Service", detail=orchestration_http_url())
            )
        start_api()
    except Exception as e:
        print(f"[FATAL] Orchestration Service failed to start: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if queue:
            queue.put(ServiceFailed("Orchestration Service", error=str(e)))


def run_worker(queue=None):
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed

    try:
        if queue:
            queue.put(ServiceStarting("Orchestration Worker"))

        # When the orchestration HTTP server runs the deployment dispatcher
        # in-process (the default — see server.py), this standalone worker
        # process would compete for the same Redis stream messages and
        # additionally cannot reach the in-process WorkerRegistry. So we
        # short-circuit to an idle loop here.
        if os.environ.get("INFERIA_INPROC_DEPLOYMENT_WORKER", "1") != "0":
            import time

            if queue:
                queue.put(
                    ServiceStarted(
                        "Orchestration Worker",
                        detail="Idle (dispatcher co-located in HTTP server)",
                    )
                )
            while True:
                time.sleep(3600)
            return

        import asyncio
        from orchestration.models.model_deployment.worker_main import (
            main,
        )

        if queue:
            queue.put(
                ServiceStarted(
                    "Orchestration Worker", detail="Connected to message broker"
                )
            )
        asyncio.run(main())
    except Exception as e:
        print(f"[FATAL] Orchestration Worker failed to start: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if queue:
            queue.put(ServiceFailed("Orchestration Worker", error=str(e)))


def run_nosana_sidecar(queue=None, env: str = "production"):
    """
    Runs the DePIN Sidecar (Node.js service).
    """
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sidecar_dir = os.path.join(
        base_dir, "orchestration/services/depin-sidecar"
    )

    print(f"[DePIN] Starting Sidecar from {sidecar_dir}")

    if not os.path.isdir(sidecar_dir):
        print(f"[DePIN] Error: Sidecar directory not found at {sidecar_dir}")
        return

    node_modules = os.path.join(sidecar_dir, "node_modules")

    try:
        if queue:
            queue.put(ServiceStarting("nosana-sidecar"))
        if not os.path.isdir(node_modules):
            if env != "dev":
                raise RuntimeError("Rebuild the optional compute component before starting it")
            subprocess.run(["npm", "ci"], cwd=sidecar_dir, check=True)

        # Keep database credentials, worker signing keys and unrelated provider
        # settings out of the optional child process.
        allowed = {
            "PATH", "HOME", "TMPDIR", "LANG", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "APP_PORT", "API_GATEWAY_URL",
            "INTERNAL_API_KEY", "ORCHESTRATOR_URL", "DEPIN_SIDECAR_PORT",
            "DEPLOYMENT_START_TIMEOUT_MS", "NOSANA_API_URL", "NOSANA_CLIENT_MANAGER_URL",
            "NOSANA_INGRESS_DOMAIN", "SOLANA_RPC_URL",
        }
        node_env = {key: value for key, value in os.environ.items() if key in allowed}
        node_env["NODE_ENV"] = "development" if env == "dev" else "production"
        # Unified single-port deployment mounts the gateway at /api on APP_PORT;
        # the sidecar must poll /api/internal/config/credentials or it hits the
        # SPA catch-all and loads no DePIN credentials. See
        # _sidecar_api_gateway_url. An explicit API_GATEWAY_URL (split mode) wins.
        node_env["API_GATEWAY_URL"] = _sidecar_api_gateway_url(node_env)
        # The sidecar also calls BACK to the orchestration control plane
        # (watchdog + job monitoring) via ORCHESTRATOR_URL, and binds its own
        # HTTP/WS port. Derive both from the same env knobs the Python side uses
        # so a host-network port remap reaches the right place and the sidecar's
        # bind matches the URL the control plane dials. setdefault → an explicit
        # ORCHESTRATOR_URL / DEPIN_SIDECAR_PORT (split mode) still wins.
        node_env.setdefault("ORCHESTRATOR_URL", orchestration_http_url())
        node_env.setdefault("DEPIN_SIDECAR_PORT", depin_sidecar_port())

        print("[DePIN] Launching sidecar...")
        cmd = ["node", "dist/server.js"]
        if env == "dev":
            cmd = ["node", "node_modules/ts-node/dist/bin.js", "src/server.ts"]

        # Keep this child alive for the supervisor, and reap Node on shutdown.
        previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            process = subprocess.Popen(cmd, cwd=sidecar_dir, env=node_env)
            try:
                if queue:
                    queue.put(ServiceStarted("nosana-sidecar", "Node.js"))
                raise SystemExit(process.wait())
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        finally:
            signal.signal(signal.SIGTERM, previous)

    except FileNotFoundError as e:
        print("[Nosana] Error: missing Node.js runtime or build tool.")
        if queue:
            queue.put(ServiceFailed("nosana-sidecar", str(e)))
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as e:
        print("[DePIN] Sidecar process failed")
        if queue:
            queue.put(ServiceFailed("nosana-sidecar", str(e)))
    except Exception as e:
        print(f"[Nosana] Error: {e}")
        if queue:
            queue.put(ServiceFailed("nosana-sidecar", str(e)))


def _set_unified_loopback_env(port: int) -> None:
    """Point the co-located services at each other through the unified MOUNT
    prefixes on the loopback. In unified mode the gateway is mounted at /api and
    inference at /inf on the SAME port, so a co-located service calling the other
    must use those prefixes. The inference data plane calls the gateway's
    ``/internal/*`` (policy, context/resolve, completions, logs) via
    ``API_GATEWAY_URL``, and the gateway reaches inference via ``INFERENCE_URL``.
    Left at their split-mode defaults (gateway ``localhost:8000`` bare,
    inference ``localhost:8001``) the bare ``/internal/...`` path falls through
    to the ``/`` SPA StaticFiles catch-all → 405 Method Not Allowed on POST
    (the visible "Method Not Allowed" in the sandbox chat and elsewhere), and
    ``:8001`` no longer exists. setdefault so an explicit env (e.g. split mode)
    still wins. MUST run before the service configs are imported — they read
    these env vars at import time.
    """
    os.environ.setdefault("API_GATEWAY_URL", f"http://localhost:{port}/api")
    os.environ.setdefault("INFERENCE_URL", f"http://localhost:{port}/inf")


def _sidecar_api_gateway_url(env: dict) -> str:
    """Gateway base URL the DePIN sidecar polls for /internal/config/credentials.

    The sidecar runs as its OWN process (it does not inherit
    _set_unified_loopback_env's os.environ mutations), so it must derive the
    same unified mount itself. In unified single-port mode the gateway is
    mounted at ``/api`` on APP_PORT; WITHOUT the ``/api`` prefix the request
    falls through to the ``/`` SPA StaticFiles catch-all and returns HTML, so
    ``data.providers`` is undefined, the sidecar loads ZERO credentials, and
    the optional sidecar reports ``disabled`` -> deploys 503
    with "Nosana Service '<name>' not initialized". An explicit API_GATEWAY_URL
    (split mode, where the gateway is a different host) is preserved.
    """
    explicit = env.get("API_GATEWAY_URL")
    if explicit:
        return explicit
    port = env.get("APP_PORT", "8000")
    return f"http://localhost:{port}/api"


def run_unified_web(queue=None):
    """Serve the entire web surface (/api gateway, /inf inference, root /v2 OCI
    mirror, / dashboard SPA) from ONE uvicorn on APP_PORT. Replaces the separate
    api-gateway(:8000) + inference(:8001) + dashboard(:3001) processes."""
    port = int(os.environ.get("APP_PORT", "8000"))
    # Set inter-service loopback URLs BEFORE importing the configs (read at import).
    _set_unified_loopback_env(port)

    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed
    import uvicorn
    from api_gateway.config import settings as gw

    try:
        if queue:
            queue.put(ServiceStarting("Web (api+inf+dashboard)"))
        kwargs = dict(
            host=gw.host,
            port=port,
            log_level=gw.log_level.lower(),
            proxy_headers=gw.proxy_headers,
            access_log=False,
            timeout_graceful_shutdown=90,
        )
        fwd = getattr(gw, "forwarded_allow_ips", None)
        if fwd is not None:
            kwargs["forwarded_allow_ips"] = fwd
        if queue:
            queue.put(ServiceStarted("Web", detail=f"http://0.0.0.0:{port} (/api /inf /v2 /)"))
        uvicorn.run("unified_web.app:app", **kwargs)
    except Exception as e:
        print(f"[FATAL] Unified web failed to start: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        if queue:
            queue.put(ServiceFailed("Web", error=str(e)))
        raise


def _orchestration_process_specs():
    from orchestration.provisioning.engine.registry import ADAPTER_REGISTRY

    from orchestration.recipes import known_engines
    known_engines()  # Validate overrides before starting either service.
    processes = [("orchestration-api", run_orchestration_service)]
    if os.environ.get("INFERIA_INPROC_DEPLOYMENT_WORKER", "1") == "0":
        processes.append(("orchestration-worker", run_worker))
    if any(c.CAPABILITIES.requires_sidecar for c in ADAPTER_REGISTRY.values()):
        processes.append(("nosana-sidecar", run_nosana_sidecar))
    return processes


def _unified_process_specs():
    return [("unified-web", run_unified_web), *_orchestration_process_specs()]


def run_dashboard(queue=None):
    """
    Runs the Dashboard on a separate HTTP server (port 3001).
    """
    from startup_events import ServiceStarting, ServiceStarted, ServiceFailed
    import http.server
    import socketserver

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dashboard_dir = os.path.join(base_dir, "dashboard")
    port = 3001

    if not os.path.isdir(dashboard_dir):
        print(f"[Dashboard] Error: Dashboard directory not found at {dashboard_dir}")
        if queue:
            queue.put(
                ServiceFailed("Dashboard", f"Directory not found: {dashboard_dir}")
            )
        return

    try:
        if queue:
            queue.put(ServiceStarting("Dashboard"))
        os.chdir(dashboard_dir)

        class SPAHandler(http.server.SimpleHTTPRequestHandler):
            extensions_map = {
                **http.server.SimpleHTTPRequestHandler.extensions_map,
                ".js": "application/javascript",
                ".mjs": "application/javascript",
                ".css": "text/css",
                ".json": "application/json",
                ".svg": "image/svg+xml",
                ".woff": "font/woff",
                ".woff2": "font/woff2",
            }

            def do_GET(self):
                """Override to handle SPA routing."""
                # Get the physical path for the request
                path = self.translate_path(self.path)
                
                # If path doesn't exist, check if we should serve index.html
                if not os.path.exists(path):
                    # Only fallback if it's not a request for a static asset (no extension or .html)
                    _, ext = os.path.splitext(self.path)
                    if not ext or ext.lower() in [".html", ".htm"]:
                        self.path = "/index.html"
                
                return super().do_GET()

            def log_message(self, format, *args):
                pass

        with socketserver.TCPServer(("", port), SPAHandler) as httpd:
            print(f"[Dashboard] Serving at http://localhost:{port}/")
            if queue:
                queue.put(ServiceStarted("Dashboard", f"http://localhost:{port}/"))
            httpd.serve_forever()

    except OSError as e:
        if "Address already in use" in str(e):
            print(f"[Dashboard] Port {port} already in use")
            if queue:
                queue.put(ServiceFailed("Dashboard", f"Port {port} already in use"))
        else:
            if queue:
                queue.put(ServiceFailed("Dashboard", str(e)))
    except Exception as e:
        print(f"[Dashboard] Error: {e}")
        if queue:
            queue.put(ServiceFailed("Dashboard", str(e)))

def build_dashboard():
    """Build from the source checkout. Only replace assets after a successful build."""
    from pathlib import Path

    base = Path(__file__).resolve().parents[1]
    source = base.parent / "apps" / "dashboard"
    if not (source / "package-lock.json").is_file():
        raise RuntimeError("Dashboard source unavailable. Use an editable monorepo checkout for dev builds.")
    subprocess.run(["npm", "ci"], cwd=source, check=True)
    subprocess.run(["npm", "run", "build"], cwd=source, check=True)
    if not (source / "dist" / "index.html").is_file():
        raise RuntimeError("Dashboard build did not produce index.html")
    shutil.copytree(source / "dist", base / "dashboard", dirs_exist_ok=True)


def build_sidecar():
    """
    Builds the DePIN Sidecar (Node.js service).
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sidecar_dir = os.path.join(
        base_dir, "orchestration/services/depin-sidecar"
    )

    print(f"[inferia:init] Building Sidecar at {sidecar_dir}")

    if not os.path.isdir(sidecar_dir):
        print(f"[inferia:init] Error: Sidecar directory not found at {sidecar_dir}")
        return

    node_modules = os.path.join(sidecar_dir, "node_modules")

    try:
        if not os.path.isdir(node_modules):
            print("[inferia:init] Installing sidecar dependencies...")
            subprocess.run(["npm", "ci"], cwd=sidecar_dir, check=True)

        print("[inferia:init] Building sidecar...")
        subprocess.run(["npm", "run", "build"], cwd=sidecar_dir, check=True)
        print("[inferia:init] Sidecar built successfully.")

    except FileNotFoundError:
        print(
            "[inferia:init] Error: 'npm' command not found. Ensure Node.js is installed."
        )
    except subprocess.CalledProcessError as e:
        print(f"[inferia:init] Sidecar build failed: {e}")
    except Exception as e:
        print(f"[inferia:init] Error building sidecar: {e}")


def run_write_dashboard_config(dashboard_dir: str | None = None) -> None:
    """Write window.__RUNTIME_CONFIG__ = {...}; to the installed dashboard's config.js.

    Dashboard URLs are env-only: DASHBOARD_API_GATEWAY_URL, DASHBOARD_INFERENCE_URL,
    DASHBOARD_WEB_SOCKET_URL, DASHBOARD_SIDECAR_URL. If a var is unset or empty,
    API_GATEWAY_URL defaults to "/api" and INFERENCE_URL defaults to "/inf" so the
    single-port unified image works same-origin without extra config. WEB_SOCKET_URL
    and SIDECAR_URL default to empty string (callers construct them from the origin).

    The function is intentionally import-light and DB-free so it can be called
    from entrypoint.sh before the database is available.
    """
    import json

    # Resolve the dashboard directory (repo/src root = parent of the cli package).
    if dashboard_dir is None:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        dashboard_dir = os.path.join(base, "dashboard")

    if not os.path.isdir(dashboard_dir):
        # No bundled dashboard (e.g. headless / server-only installs). No-op.
        return

    config = {
        "API_GATEWAY_URL": os.environ.get("DASHBOARD_API_GATEWAY_URL", "") or "/api",
        "INFERENCE_URL": os.environ.get("DASHBOARD_INFERENCE_URL", "") or "/inf",
        "WEB_SOCKET_URL": os.environ.get("DASHBOARD_WEB_SOCKET_URL", "") or "",
        "SIDECAR_URL": os.environ.get("DASHBOARD_SIDECAR_URL", "") or "",
        # Auth mode is runtime-configurable (not baked into the SPA build): the
        # dashboard reads AUTH_PROVIDER from this runtime config so a single image
        # serves local / oidc / inferiaauth. Falls back to VITE_AUTH_PROVIDER, then
        # AUTH_PROVIDER. Empty => the SPA's built-in default ("local").
        "AUTH_PROVIDER": (
            os.environ.get("VITE_AUTH_PROVIDER")
            or os.environ.get("AUTH_PROVIDER", "")
            or ""
        ),
        # External IdP base URL for SSO logout (inferiaauth / oidc modes). The
        # dashboard uses this to build the sso-logout redirect URL at sign-out.
        # Prefers VITE_EXTERNAL_AUTH_URL (Vite convention), falls back to
        # EXTERNAL_AUTH_URL (plain env). Empty => no IdP-level logout attempt.
        "EXTERNAL_AUTH_URL": (
            os.environ.get("VITE_EXTERNAL_AUTH_URL")
            or os.environ.get("EXTERNAL_AUTH_URL", "")
            or ""
        ),
    }

    config_js_path = os.path.join(dashboard_dir, "config.js")
    with open(config_js_path, "w", encoding="utf-8") as f:
        f.write("window.__RUNTIME_CONFIG__ = " + json.dumps(config) + ";")

    print(
        f"[inferiallm write-dashboard-config] wrote {config_js_path} "
        f"(api_gateway_url={config['API_GATEWAY_URL']!r}, "
        f"inference_url={config['INFERENCE_URL']!r}, "
        f"web_socket_url={config['WEB_SOCKET_URL']!r}, "
        f"sidecar_url={config['SIDECAR_URL']!r})"
    )


def run_migrate():
    """Apply pending database migrations without full init."""
    import asyncio
    from cli.init import run_migrations

    asyncio.run(run_migrations())


def run_init(env: str = "production"):
    from cli.init import init_databases

    init_databases()
    if env == "dev":
        build_dashboard()
        if "nosana-sidecar" in dict(_orchestration_process_specs()):
            build_sidecar()
    else:
        print("[inferia:init] Running in production mode: skipping builds.")


def _supervise(specs, env):
    """Stop siblings on exit so a partial control plane cannot appear healthy."""
    from common.service_ports import validate_listener_ports

    names = {name for name, _ in specs}
    validate_listener_ports(web="unified-web" in names, sidecar="nosana-sidecar" in names)
    queue = multiprocessing.Queue()
    children = []
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        for name, target in specs:
            args = (queue, env) if target is run_nosana_sidecar else (queue,)
            child = multiprocessing.Process(target=target, name=name, args=args)
            child.start()
            children.append(child)
        ui = StartupUI(queue, total=len(children))
        ui.run(children)
        ready = wait([child.sentinel for child in children])
        stopped = next(child for child in children if child.sentinel in ready)
        stopped.join()
        raise SystemExit(f"{stopped.name} exited unexpectedly (code {stopped.exitcode})")
    except KeyboardInterrupt:
        print("[CLI] Stopping InferiaLLM")
    finally:
        signal.signal(signal.SIGTERM, previous)
        for child in children:
            if child.is_alive():
                child.terminate()
        import time

        deadline = time.monotonic() + 110
        for child in children:
            child.join(timeout=max(0, deadline - time.monotonic()))
            if child.is_alive():
                child.kill()
                child.join()
        queue.close()


def run_orchestration_stack(env: str = "production"):
    _supervise(_orchestration_process_specs(), env)


def run_all(env: str = "production"):
    _supervise(_unified_process_specs(), env)


def main(argv=None):
    _load_env()

    if argv is None:
        argv = sys.argv[1:]

    parser = argparse.ArgumentParser(
        prog="inferiallm",
        description="InferiaLLM CLI – distributed inference & orchestration platform",
    )
    sub = parser.add_subparsers(
        dest="command", required=True, help="Available commands"
    )

    init_parser = sub.add_parser("init", help="Initialize Inferia databases")
    init_parser.add_argument(
        "--env",
        choices=["dev", "production"],
        default="production",
        help="Environment to initialize for (default: production)",
    )

    sub.add_parser("migrate", help="Apply pending database migrations")

    # --- New START Command ---
    start_parser = sub.add_parser("start", help="Start Inferia services")
    start_parser.add_argument(
        "service",
        nargs="?",
        default="all",
        choices=[
            "all",
            "api-gateway",
            "inference",
            "orchestration",
        ],
        help="Service to start (default: all)",
    )
    start_parser.add_argument(
        "--env",
        choices=["dev", "production"],
        default="production",
        help="Environment to run in (default: production)",
    )

    # --- write-dashboard-config ---
    wdc_parser = sub.add_parser(
        "write-dashboard-config",
        help="Write dashboard runtime config.js from DASHBOARD_* env vars",
    )
    wdc_parser.add_argument(
        "--dashboard-dir",
        type=str,
        default=None,
        dest="dashboard_dir",
        help="Override the installed dashboard directory (useful for tests)",
    )

    # --- providers sub-command ---
    providers_parser = sub.add_parser(
        "providers",
        help="Manage provider credentials (DB-backed)",
    )
    providers_sub = providers_parser.add_subparsers(
        dest="providers_action", required=True, help="Action"
    )

    providers_sub.add_parser("enabled", help="Validate and print enabled compute plugins as JSON")

    # list
    list_p = providers_sub.add_parser("list", help="List provider credentials")
    list_p.add_argument(
        "--provider",
        choices=["aws", "gcp", "azure", "ibm", "nosana"],
        default=None,
        help="Filter by provider",
    )

    # add
    add_p = providers_sub.add_parser("add", help="Add a provider credential")
    add_p.add_argument("provider", choices=["aws", "gcp", "azure", "ibm", "nosana"])
    add_p.add_argument("--name", required=True, help="Credential name (e.g. prod, default)")
    add_p.add_argument("--type", required=True, dest="type", help="Credential type (e.g. api_key, access_key_id)")
    add_p.add_argument("--value", required=True, help="Credential value (plaintext)")
    add_p.add_argument("--active", default="true", help="Is active (true/false, default: true)")

    # remove
    rm_p = providers_sub.add_parser("remove", help="Remove a provider credential")
    rm_p.add_argument("provider", choices=["aws", "gcp", "azure", "ibm", "nosana"])
    rm_p.add_argument("--name", required=True, help="Credential name to remove")

    # update
    upd_p = providers_sub.add_parser("update", help="Update an existing provider credential")
    upd_p.add_argument("provider", choices=["aws", "gcp", "azure", "ibm", "nosana"])
    upd_p.add_argument("--name", required=True, help="Credential name to update")
    upd_p.add_argument("--type", default=None, dest="type", help="Credential type (required for cloud providers)")
    upd_p.add_argument("--value", default=None, help="New value")
    upd_p.add_argument("--active", default=None, help="Set active state (true/false)")

    # --- models sub-command -------------------------------------------------
    models_parser = sub.add_parser(
        "models",
        help="Inspect the model cache and import models staged on disk",
    )
    models_sub = models_parser.add_subparsers(
        dest="models_action", required=True, help="Action",
    )

    ls_p = models_sub.add_parser("list", help="List cached models")

    imp_p = models_sub.add_parser(
        "import",
        help="Import a model staged in the cache volume's import/ directory",
    )
    imp_p.add_argument(
        "--from", dest="from_", required=True, metavar="NAME",
        help="Entry name under the cache import/ directory",
    )
    imp_p.add_argument("--model-id", required=True, help="Model id to cache it as")
    imp_p.add_argument(
        "--format", choices=["hf", "ollama"], default="hf",
        help="Staging layout (default: hf)",
    )
    imp_p.add_argument(
        "--revision", default=None,
        help="HF revision (default: main) or Ollama tag (default: latest)",
    )
    imp_p.add_argument("--engine", default=None, help="Engine hint")

    for _p in (ls_p, imp_p):
        _p.add_argument(
            "--orchestration-url", default=None,
            help="Orchestration service URL (default: http://localhost:8080)",
        )
        _p.add_argument(
            "--internal-api-key", default=None,
            help="Internal API key (default: INTERNAL_API_KEY env var)",
        )

    # --- worker sub-command -------------------------------------------------
    worker_parser = sub.add_parser(
        "worker",
        help="Incubate an inferia-worker node (mint bootstrap token, scaffold compose)",
    )
    worker_sub = worker_parser.add_subparsers(
        dest="worker_action", required=True, help="Action",
    )

    # worker token — mint and print
    tok_p = worker_sub.add_parser(
        "token",
        help="Mint a bootstrap token for a pool and print a .env snippet",
    )
    tok_p.add_argument("--pool-id", required=True, help="UUID of the target compute pool")
    tok_p.add_argument(
        "--ttl-hours", type=int, default=1,
        help="Token lifetime in hours (1-24, default 1)",
    )
    tok_p.add_argument(
        "--orchestration-url",
        default=None,
        help="Orchestration service URL (default: http://localhost:8080)",
    )
    tok_p.add_argument(
        "--internal-api-key",
        default=None,
        help="Internal API key (default: INTERNAL_API_KEY env var)",
    )
    tok_p.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    # worker compose — scaffold a ready-to-run docker-compose directory
    cmp_p = worker_sub.add_parser(
        "compose",
        help="Scaffold an inferia-worker compose dir for a fresh GPU host",
    )
    cmp_p.add_argument("--pool-id", required=True, help="UUID of the target compute pool")
    cmp_p.add_argument(
        "--node-name", required=True,
        help="Stable node name unique within the pool",
    )
    cmp_p.add_argument(
        "--advertise-url", required=True,
        help="URL the control plane will use to reach this worker's inference port",
    )
    cmp_p.add_argument(
        "--out-dir", default="./inferia-worker-deploy",
        help="Directory to write .env + docker-compose.yml into",
    )
    cmp_p.add_argument(
        "--ttl-hours", type=int, default=1,
        help="Bootstrap token lifetime in hours (1-24, default 1)",
    )
    cmp_p.add_argument(
        "--worker-image",
        default=None,
        help="Override the worker image selected by the control plane (repository:tag).",
    )
    cmp_p.add_argument(
        "--inference-port", type=int, default=8080,
        help="Host port to publish the worker's inference endpoint on",
    )
    cmp_p.add_argument(
        "--orchestration-url",
        default=None,
        help="Orchestration service URL (default: http://localhost:8080)",
    )
    cmp_p.add_argument(
        "--internal-api-key",
        default=None,
        help="Internal API key (default: INTERNAL_API_KEY env var)",
    )
    cmp_p.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    # worker list — show workers in a pool
    list_w = worker_sub.add_parser(
        "list",
        help="List inferia-worker rows in a pool",
    )
    list_w.add_argument("--pool-id", required=True, help="UUID of the target compute pool")
    list_w.add_argument(
        "--orchestration-url",
        default=None,
        help="Orchestration service URL (default: http://localhost:8080)",
    )
    list_w.add_argument(
        "--internal-api-key",
        default=None,
        help="Internal API key (default: INTERNAL_API_KEY env var)",
    )
    list_w.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    # --- node sub-command (node-centric API) -------------------------------
    node_parser = sub.add_parser(
        "node",
        help="Manage compute nodes (list, label, remove)",
    )
    node_sub = node_parser.add_subparsers(
        dest="node_action", required=True, help="Action",
    )

    # node list
    nl = node_sub.add_parser("list", help="List nodes (optionally filter by labels)")
    nl.add_argument("--label", action="append", default=[], help="Filter by label key=value (AND)")
    nl.add_argument("--org-id", default=None)
    nl.add_argument("--orchestration-url", default=None)
    nl.add_argument("--internal-api-key", default=None)

    # node labels {set,del,get}
    nl_labels = node_sub.add_parser("labels", help="Manage node labels")
    nl_lab_sub = nl_labels.add_subparsers(
        dest="labels_action", required=True, help="Action",
    )

    nl_set = nl_lab_sub.add_parser("set", help="Upsert labels on a node")
    nl_set.add_argument("node_id")
    nl_set.add_argument("kv", nargs="+", help="key=value pairs")
    nl_set.add_argument("--orchestration-url", default=None)
    nl_set.add_argument("--internal-api-key", default=None)
    nl_set.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    nl_del = nl_lab_sub.add_parser("del", help="Remove labels from a node")
    nl_del.add_argument("node_id")
    nl_del.add_argument("keys", nargs="+", help="label keys to remove")
    nl_del.add_argument("--orchestration-url", default=None)
    nl_del.add_argument("--internal-api-key", default=None)
    nl_del.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    nl_get = nl_lab_sub.add_parser("get", help="Print a node's labels as JSON")
    nl_get.add_argument("node_id")
    nl_get.add_argument("--orchestration-url", default=None)
    nl_get.add_argument("--internal-api-key", default=None)
    nl_get.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    # node rm
    n_rm = node_sub.add_parser("rm", help="Soft-delete a node")
    n_rm.add_argument("node_id")
    n_rm.add_argument("--orchestration-url", default=None)
    n_rm.add_argument("--internal-api-key", default=None)
    n_rm.add_argument(
        "--org-id", default=None,
        help="Organization the command acts in (default: INFERIA_ORG_ID env var)",
    )

    # node pool …
    np = node_sub.add_parser("pool", help="Pool management")
    np_sub = np.add_subparsers(dest="pool_action", required=True, help="Pool action")

    # node pool aws-config POOL_ID …
    np_cfg = np_sub.add_parser("aws-config", help="Configure AWS metadata on a pool")
    np_cfg.add_argument("pool_id", help="Pool ID (UUID)")
    np_cfg.add_argument("--subnet", required=True, help="VPC subnet ID (subnet-…)")
    np_cfg.add_argument(
        "--security-group",
        action="append",
        default=[],
        dest="security_group",
        help="Security group ID (sg-…) — pass multiple times",
    )
    np_cfg.add_argument("--ami", default=None, help="AMI ID (ami-…) — defaults to auto-detect DLAMI")
    np_cfg.add_argument("--iam-profile", default=None, dest="iam_profile",
                        help="IAM instance profile ARN")
    np_cfg.add_argument("--root-gb", type=int, default=None, dest="root_gb",
                        help="Root EBS volume in GB (10..16384, default 100)")
    np_cfg.add_argument("--image-tag", default=None, dest="image_tag",
                        help="inferia-worker Docker image tag (default 'latest')")
    np_cfg.add_argument("--orchestration-url", default=None)
    np_cfg.add_argument("--internal-api-key", default=None)
    np_cfg.add_argument("--org-id", default=None)

    # node pool show POOL_ID
    np_show = np_sub.add_parser("show", help="Show pool details")
    np_show.add_argument("pool_id", help="Pool ID (UUID)")
    np_show.add_argument("--orchestration-url", default=None)
    np_show.add_argument("--internal-api-key", default=None)
    np_show.add_argument("--org-id", default=None)

    if not argv or argv == ["help"]:
        parser.print_help()
        return
    args = parser.parse_args(argv)
    cmd = args.command

    try:
        if cmd == "start":
            if args.service == "all":
                run_all(env=args.env)
            elif args.service == "api-gateway":
                run_api_gateway_service()
            elif args.service == "inference":
                run_inference_service()
            elif args.service == "orchestration":
                run_orchestration_stack(env=args.env)

        elif cmd == "init":
            env = getattr(args, "env", "production")
            run_init(env=env)

        elif cmd == "migrate":
            run_migrate()

        elif cmd == "write-dashboard-config":
            dashboard_dir = getattr(args, "dashboard_dir", None)
            run_write_dashboard_config(dashboard_dir=dashboard_dir)

        elif cmd == "providers":
            if args.providers_action == "enabled":
                import json
                from orchestration.provisioning.engine.registry import get_provider_info
                print(json.dumps(get_provider_info(), indent=2))
                return
            from cli.providers import run_providers_command
            run_providers_command(args)

        elif cmd == "models":
            from cli.models import run_models_command
            run_models_command(args)

        elif cmd == "worker":
            from cli.worker import run_worker_command
            run_worker_command(args)

        elif cmd == "node":
            from cli.node import run_node_command
            run_node_command(args)

        else:
            print(f"Unknown command: {cmd}")
            sys.exit(1)

    except KeyboardInterrupt:
        print("\nShutting down Inferia...")
        sys.exit(0)


if __name__ == "__main__":
    main()
