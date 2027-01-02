"""Run a disposable, loopback-only installation against the llm-d echo simulator."""

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import asyncpg
import httpx
import redis

from scripts.setup.inferia_setup import build_env, gen_fernet_key, gen_hex, gen_password
from scripts.smoke import inference_load
from scripts.smoke.simulator import api, attach

ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
EMAIL = "lab@example.com"


def ports(web_port=0):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(5)]
        for index, sock in enumerate(sockets):
            sock.bind((HOST, 0 if index else web_port))
        return [str(sock.getsockname()[1]) for sock in sockets]


@contextmanager
def service(command, **kwargs):
    process = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def listening(port):
    with socket.create_connection((HOST, int(port)), 1):
        return True


def wait_for(process, check):
    for _ in range(180):
        if process.poll() is not None:
            raise SystemExit(f"{process.args[0]} exited before it was ready")
        try:
            if check():
                return
        except (OSError, httpx.TransportError):
            pass
        time.sleep(0.25)
    raise SystemExit(f"Timed out waiting for {process.args[0]}")


async def provision_quota(dsn, org, requests):
    # Only called on the empty, disposable database created in run().
    db = await asyncpg.connect(dsn)
    try:
        await db.execute(
            """INSERT INTO policies (id, org_id, policy_type, config_json, created_at, updated_at)
               VALUES ('lab-quota', $1, 'quota', $2, timezone('utc', now()), timezone('utc', now()))""",
            org,
            json.dumps({"request_limit": requests, "token_limit": requests * 128}),
        )
    finally:
        await db.close()


async def reconcile(env, expected, *, failures=None):
    db = await asyncpg.connect(env["DATABASE_URL"])
    cache = redis.Redis(
        host=HOST,
        port=int(env["REDIS_PORT"]),
        db=int(env["REDIS_DB"]),
        password=env["REDIS_PASSWORD"],
        socket_timeout=2,
    )
    try:
        for _ in range(100):
            logs, tokens, failed, partial, estimates, requests, total, captured = await db.fetchrow("""
                SELECT count(*) FILTER (WHERE status_code = 200),
                       coalesce(sum(total_tokens) FILTER (WHERE status_code = 200), 0),
                       count(*) FILTER (WHERE status_code <> 200),
                       count(*) FILTER (WHERE status_code >= 400 AND is_streaming AND total_tokens > 0),
                       coalesce(sum(total_tokens) FILTER (WHERE status_code >= 400 AND is_streaming), 0),
                       (SELECT coalesce(sum(request_count), 0) FROM usage_stats),
                       (SELECT coalesce(sum(total_tokens), 0) FROM usage_stats),
                       count(*) FILTER (WHERE ip_address IS NOT NULL
                            OR coalesce(request_payload::text, 'null') != 'null')
                FROM inference_logs
            """)
            if captured:
                raise SystemExit(f"{captured} logs retained an address or request body")
            counters = {
                name: sum(
                    int(cache.get(k) or 0) for k in cache.scan_iter(f"usage:*:{name}")
                )
                for name in ("requests", "tokens")
            }
            if (
                logs == expected and (failures is None or failed == failures)
                and requests == counters["requests"] == logs + partial
                and tokens + estimates == total == counters["tokens"]
                and (tokens > 0 if expected else tokens == 0)
            ):
                print(
                    f"Verified {logs} requests and {tokens} tokens in logs, daily usage and Redis."
                )
                if failed:
                    print(f"{failed} failed streams, {partial} with partial usage ({estimates} tokens).")
                return tokens
            await asyncio.sleep(0.1)
        raise SystemExit(
            f"Usage mismatch. Expected {expected} successes, "
            f"logs {logs}/{tokens}, failures {failed}, partial {partial}/{estimates}, "
            f"daily usage {requests}/{total}, Redis {counters}"
        )
    finally:
        cache.close()
        await db.close()


async def verify_load(env, report, plan, returncode):
    """Check accounting independently from load generation and latency."""
    scheduled = attempted = success = 0
    errors = Counter()
    failed_phases = []
    try:
        with report.open(encoding="utf-8") as rows:
            for index, ((rate, seconds), line) in enumerate(
                zip(plan.phases, rows, strict=True), 1
            ):
                row = json.loads(line)
                if (
                    row["phase"] != index
                    or row["phase_count"] != len(plan.phases)
                    or (row["target_rps"], row["seconds"]) != (rate, seconds)
                    or row["p99_limit_ms"] != plan.p99_ms
                ):
                    raise ValueError
                # Validate request, drop and histogram counts using the same
                # rules as the standalone generator's offline report reader.
                summary = inference_load.merge_phase([row])
                scheduled += summary["scheduled"]
                attempted += summary["attempted"]
                success += summary["success"]
                errors.update(summary["errors"])
                if not summary["passed"]:
                    failed_phases.append(index)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        raise SystemExit(
            f"Incomplete or invalid load report (probe exit {returncode}). "
            "Cannot verify usage without complete phase counts."
        ) from None

    failed = bool(failed_phases or returncode or success != scheduled)
    if failed:
        print(
            f"Load probe failed (exit {returncode}, failed phases {failed_phases}). "
            f"Scheduled {scheduled}, attempted {attempted}, successful {success}, "
            f"unsubmitted {scheduled - attempted}, failed attempts {attempted - success}. "
            f"Errors {dict(errors)}. First-token p99 limit {plan.p99_ms} ms.",
            file=sys.stderr,
            flush=True,
        )
        if attempted != success:
            print(
                "Comparing usage with successful streams. Some failed attempts "
                "may also have reached the server.",
                file=sys.stderr,
            )
    tokens = await reconcile(env, success)
    if failed:
        raise SystemExit("Usage matched successful streams, but the load probe failed.")
    return tokens


def sign_in(client, env):
    token = api(
        client,
        "POST",
        "/auth/login",
        json={"username": EMAIL, "password": env["SUPERADMIN_PASSWORD"]},
    )
    client.headers["Authorization"] = "Bearer " + token["access_token"]


def run(path, args, *, exercise=None, extra_requests=0, gateways=1):
    flags = ["--phases", args.phases, "--p99-ms", str(args.p99_ms)]
    plan = inference_load.parse_args(flags)
    expected = sum(rate * seconds for rate, seconds in plan.phases)
    preview = args.preview or args.check_preview
    app, http, grpc, pg, cache = ports(args.port)
    origin = f"http://{HOST}:{app}"
    catalog = path / "endpoints.yaml"
    template = (ROOT / "plugins/managed-endpoints/example.yaml").read_text()
    catalog.write_text(template)
    password = gen_password()
    env = build_env(
        origin=origin,
        app_port=int(app),
        auth_mode="local",
        email=EMAIL,
        password=gen_password(),
        pg_password=password,
        secrets_map=dict(
            JWT_SECRET_KEY=gen_hex(),
            INTERNAL_API_KEY=gen_hex(),
            SECRET_ENCRYPTION_KEY=gen_fernet_key(),
            LOG_ENCRYPTION_KEY=gen_hex(),
        ),
    )
    dsn = f"postgresql://inferia:{password}@{HOST}:{pg}/inferia"
    env.update(
        PATH=os.environ["PATH"],
        HOME=str(path),
        HOST=HOST,
        ALLOWED_ORIGINS=origin,
        INFERIA_MAINTENANCE_FILE=str(path / "maintenance"),
        HTTP_PORT=http,
        GRPC_PORT=grpc,
        PYTHON_DOTENV_DISABLED="1",
        LOG_LEVEL="WARNING",
        INFERIA_LOG_CLIENT_IPS="false",
        POSTGRES_DSN=dsn,
        DATABASE_URL=dsn,
        # A separate read-only connection exercises the report path.
        # An actual replica is not required for this smoke test.
        INSIGHTS_DATABASE_URL=dsn,
        API_GATEWAY_URL=origin + "/api",
        INFERENCE_URL=origin + "/inf",
        REDIS_HOST=HOST,
        REDIS_PORT=cache,
        REDIS_PASSWORD=gen_hex(),
        INFERIA_ENDPOINTS_FILE=str(catalog),
        INFERIA_DEPLOYMENT_RECIPES_FILE=str(path / "approved.json"),
        INFERIA_COMPUTE_PROVIDERS="worker,managed",
        INFERIA_WORKER_JWT_SECRET=gen_hex(),
        INFERIA_EXTENSIONS="",
        UPSTREAM_ALLOWED_INTERNAL_HOSTS=HOST,
        INFERIA_MODEL_CACHE_DIR=str(path / "models"),
    )
    (path / "pw").write_text(password)
    (path / "cache.conf").write_text(
        f'bind {HOST}\nport {cache}\nrequirepass {env["REDIS_PASSWORD"]}\nsave ""\n'
    )
    cli = Path(sys.executable).with_name("inferiallm")
    with ExitStack() as stack:
        log = stack.enter_context((path / "lab.log").open("w"))
        opts = dict(cwd=path, stdout=log, stderr=subprocess.STDOUT)
        # Only the new application receives its generated credentials.
        local = dict(opts, env={"PATH": env["PATH"], "HOME": str(path), "LC_ALL": "C"})
        subprocess.run(
            [
                "initdb",
                "-D",
                "db",
                "-U",
                "inferia",
                "-A",
                "scram-sha-256",
                "--pwfile=pw",
                "--encoding=UTF8",
            ],
            check=True,
            **local,
        )
        db = stack.enter_context(
            service(["postgres", "-D", "db", "-h", HOST, "-p", pg, "-k", ""], **local)
        )
        server = stack.enter_context(service(["redis-server", "cache.conf"], **local))
        for proc, port in [(db, pg), (server, cache)]:
            wait_for(proc, lambda port=port: listening(port))
        subprocess.run([cli, "init"], check=True, env=env, **opts)
        bootstrap = stack.enter_context(ExitStack())
        web = bootstrap.enter_context(service([cli, "start"], env=env, **opts))
        key = path / "key"
        with httpx.Client(
            base_url=origin + "/api", trust_env=False, timeout=5
        ) as client:
            wait_for(web, lambda: client.get(origin + "/readyz").status_code == 200)
            sign_in(client, env)
            org = api(client, "GET", "/auth/me")["org_id"]
            asyncio.run(provision_quota(dsn, org, expected + extra_requests + (1000 if preview else 0)))
            quota = api(client, "GET", "/management/config/quota")
            if quota["policy_type"] != "quota" or not quota.get("updated_at"):
                raise SystemExit("Dashboard cannot read the provisioned quota")
            catalog.write_text(template.replace("replace-with-organization-id", org))
            attach(client, org, "lab-model", key, path / "approved.json")
        probe = ROOT / "scripts/smoke/inference_load.py"
        phases = path / "load.jsonl"
        start = datetime.now(timezone.utc)
        result = subprocess.run(
            [
                sys.executable,
                probe,
                "--port",
                app,
                *flags,
                "--report",
                phases,
                "--run-id",
                "lab",
            ],
            env={"INFERIA_API_KEY": key.read_text(), "PATH": env["PATH"]},
            cwd=path,
        )
        tokens = asyncio.run(verify_load(env, phases, plan, result.returncode))
        with httpx.Client(
            base_url=origin + "/api", trust_env=False, timeout=10
        ) as client:
            sign_in(client, env)
            report = api(
                client,
                "GET",
                "/management/insights/summary",
                params={
                    "start_time": start.isoformat(),
                    "end_time": datetime.now(timezone.utc).isoformat(),
                },
            )
            objectives = report["targets"]
            if report["ttft_ms"]["samples"] != expected:
                raise SystemExit("Missing stream timings in service objectives")
            if not 0 <= objectives["on_time_streams"] <= expected:
                raise SystemExit("Invalid count of streams meeting the time target")
            if (
                args.p99_ms <= objectives["first_token_ms"]
                and objectives["on_time_streams"] < 0.99 * expected
            ):
                raise SystemExit("Recorded first-token target missed")
            report = report["totals"]
            if (
                report["successful_requests"] != expected
                or report["total_tokens"] != tokens
            ):
                raise SystemExit("Dashboard totals disagree with persisted usage")
            filters = api(
                client,
                "GET",
                "/management/insights/filters",
                params={
                    "start_time": start.isoformat(),
                    "end_time": datetime.now(timezone.utc).isoformat(),
                },
            )
            if filters.get("client_ip_logging") is not False or filters["ip_addresses"]:
                raise SystemExit("Unexpected client IP collection")
            if preview:
                from scripts.smoke.fixed_services import prepare

                services = prepare(stack, client, env, check=args.check_preview)
            print(
                "Dashboard totals matched. No addresses or request bodies retained in inference logs."
            )
        if exercise:
            origins = [origin]
            # Mirror the fleet's web tier. Each process shares the control
            # plane, Redis, Postgres and signing keys, with local accounting.
            for _ in range(gateways - 1):
                port = ports()[0]
                url = f"http://{HOST}:{port}"
                replica = dict(
                    env, APP_PORT=port, API_GATEWAY_URL=url + "/api",
                    INFERENCE_URL=url + "/inf",
                )
                process = stack.enter_context(service([
                    sys.executable, "-m", "uvicorn", "unified_web.app:app",
                    "--host", HOST, "--port", port, "--no-access-log", "--no-proxy-headers",
                ], env=replica, **opts))
                wait_for(process, lambda: httpx.get(
                    url + "/readyz", trust_env=False, timeout=3
                ).status_code == 200)
                origins.append(url)
            additional, billed, failed, passed = exercise(origins, key)
            total = asyncio.run(reconcile(env, expected + additional, failures=failed))
            if total != tokens + billed:
                raise SystemExit("Fleet traffic and metered tokens disagree")
            if not passed:
                raise SystemExit("Usage matched, but the load missed streams or latency targets.")
        if preview:
            from scripts.smoke.preview import launch

            bootstrap.close()
            launch(path, env, cli, opts, expected=expected, keep_open=args.preview, services=services)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phases", default="10x5")
    parser.add_argument("--p99-ms", type=int, default=500)
    parser.add_argument(
        "--port", default=0, type=int, help="Loopback web port (default: automatic)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--preview",
        action="store_true",
        help="Keep the dashboard and customer portal running",
    )
    mode.add_argument(
        "--check-preview", action="store_true", help="Test the preview and exit"
    )
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Choose a port between 0 and 65535")
    binaries = ["initdb", "postgres", "redis-server"]
    if args.preview or args.check_preview:
        binaries.extend(["pg_dump", "createdb", "pg_restore", "psql"])
    for binary in binaries:
        if not shutil.which(binary):
            parser.error(f"Add {binary} to PATH")
    try:
        response = httpx.get(f"http://{HOST}:58180/v1/models", trust_env=False)
        response.raise_for_status()
        if not any(m["id"] == "lab-model" for m in response.json()["data"]):
            parser.error("The simulator must serve lab-model")
    except httpx.HTTPError:
        parser.error("Start the llm-d echo simulator on 127.0.0.1:58180 first")
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with TemporaryDirectory(prefix="inferia-lab-") as directory:
            run(Path(directory).resolve(), args)
    except KeyboardInterrupt:
        print("Lab stopped.")
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    main()
