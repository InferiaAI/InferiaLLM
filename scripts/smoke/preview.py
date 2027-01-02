"""Exercise the optional customer and distributor paths on a fresh local lab."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import time
from urllib.parse import urlsplit

import httpx
import pyotp
import yaml

from scripts.setup.inferia_setup import gen_password
from scripts.smoke.lab import EMAIL, HOST, ROOT, reconcile, service, sign_in, wait_for
from scripts.smoke.simulator import api


def dashboard(path):
    bundled = Path(sysconfig.get_path("purelib")) / "dashboard"
    for assets in (bundled, ROOT / "apps/dashboard/dist"):
        if (assets / "index.html").is_file():
            return shutil.copytree(assets, path / "dashboard")
    raise SystemExit(
        "Install the dashboard wheel or run npm ci && npm run build in apps/dashboard"
    )


def check_restore(path, env, opts):
    """Restore into a new database on the disposable server and compare records."""
    url = urlsplit(env["DATABASE_URL"])
    if url.hostname != HOST or not url.port or url.path != "/inferia":
        raise SystemExit("Expected an isolated lab database")
    pg = dict(
        PATH=env["PATH"],
        HOME=str(path),
        PGHOST=HOST,
        PGPORT=str(url.port),
        PGUSER=url.username,
        PGPASSWORD=url.password,
        PGCONNECT_TIMEOUT="5",
    )
    archive = path / "snapshot.dump"
    subprocess.run(
        ["pg_dump", "-Fc", "-f", archive, "inferia"], env=pg, check=True, **opts
    )
    subprocess.run(["createdb", "restored"], env=pg, check=True, **opts)
    subprocess.run(
        ["pg_restore", "-e", "-d", "restored", archive], env=pg, check=True, **opts
    )
    query = """
        SELECT (SELECT count(*) FROM schema_migrations),
               (SELECT count(*) FROM inference_logs),
               (SELECT sum(request_count) FROM usage_stats),
               (SELECT sum(total_tokens) FROM usage_stats),
               (SELECT count(*) FROM inferia_hosted.requests WHERE settled_at IS NOT NULL),
               (SELECT sum(balance_micros) FROM inferia_hosted.accounts),
               (SELECT sum(total_spent_micros) FROM inferia_hosted.accounts),
               (SELECT sum(amount_micros) FROM inferia_hosted.daily_usage),
               (SELECT mode FROM inferia_hosted.signup_settings)
    """

    def totals(name):
        return subprocess.check_output(
            ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", name, "-c", query],
            env=pg,
            cwd=path,
            stderr=opts["stdout"],
        )

    if totals("inferia") != totals("restored"):
        raise SystemExit("Restored usage, migrations or balances differ")
    archive.unlink()
    print("Restored a fresh database and matched migration, usage and credit totals.")


def provision(client, origin, kind, password, *, candidate=False):
    email = f"{kind}@example.com"
    if kind == "customer":
        account = api(
            client,
            "POST",
            "/hosted/signup",
            headers={"Authorization": ""},
            json={"email": email, "password": password},
        )
    else:
        account = api(
            client, "POST", "/hosted/admin/distributors", json={"email": email}
        )
    account_id = account["account_id"]
    grant = {
        "account_id": account_id,
        "amount_micros": 5_000_000,
        "reference": f"demo-{kind}",
    }
    for expected in (True, False):
        if (
            api(client, "POST", "/hosted/admin/credits", json=grant)["credited"]
            != expected
        ):
            raise SystemExit("Unexpected credit replay result")
    headers = {"Authorization": "Bearer " + account["api_key"]}
    with httpx.Client(
        base_url=origin + "/api/hosted/v1", headers=headers, trust_env=False
    ) as user:
        if [row["id"] for row in api(user, "GET", "/models")["data"]] != ["lab-model"]:
            raise SystemExit("Unexpected model list")
        message = f"Hello from the {kind} account"
        payload = {
            "model": "lab-model",
            "messages": [{"role": "user", "content": message}],
            "stream": kind == "distributor",
            "max_tokens": 32,
        }
        result = user.post(
            "/chat/completions", json=payload, headers={"Idempotency-Key": "first"}
        )
        result.raise_for_status()
        if payload["stream"]:
            if (
                not result.text.rstrip().endswith("data: [DONE]")
                or '"error"' in result.text
            ):
                raise SystemExit("Incomplete distributor stream")
        elif (result.json()["model"] != "lab-model" or
              result.json()["choices"][0]["message"]["content"].strip() != ("Candidate" if candidate else message)):
            raise SystemExit("Customer echo mismatch")
    state = api(client, "GET", f"/hosted/admin/accounts/{account_id}")
    spent = state["total_spent_micros"]
    if (
        state["held_micros"]
        or state["total_requests"] != 1
        or spent <= 0
        or state["balance_micros"] + spent != grant["amount_micros"]
    ):
        raise SystemExit(f"Incorrect settlement for {kind}")
    print(f"Verified {kind} access, duplicate grant handling and settlement.")
    return account["api_key"]


def enroll_operator(client):
    secret = api(client, "POST", "/auth/totp/setup")["secret"]
    otp = pyotp.TOTP(secret)
    # Avoid crossing a time step during verification on a busy test runner.
    if time.time() % otp.interval > otp.interval - 2:
        time.sleep(2)
    api(client, "POST", "/auth/totp/verify", json={"totp_code": otp.now()})
    if not api(client, "GET", "/auth/me")["totp_enabled"]:
        raise SystemExit("Operator enrollment failed")
    return secret


def drain(client, origin, marker, key):
    """Withdraw the web process after the first token, then read to the end."""
    url = origin + "/inf/v1/chat/completions"
    message = " ".join(f"part{i}" for i in range(48))
    body = {
        "model": "lab-model",
        "messages": [{"role": "user", "content": message}],
        "stream": True,
        "max_tokens": 128,
    }
    with client.stream(
        "POST", url, json=body, headers={"Authorization": f"Bearer {key}"}
    ) as response:
        response.raise_for_status()
        text = []
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            for choice in json.loads(data)["choices"]:
                token = choice["delta"].get("content")
                if not token:
                    continue
                if not text:
                    marker.touch(exist_ok=False)
                    rejected = client.post(url, json={})
                    if (
                        client.get(origin + "/readyz").status_code != 503
                        or client.get(origin + "/servingz").status_code != 503
                        or client.get(origin + "/livez").status_code != 200
                        or rejected.status_code != 503
                        or rejected.headers.get("retry-after") != "30"
                    ):
                        raise SystemExit("Maintenance probes failed")
                text.append(token)
        else:
            raise SystemExit("Stream did not finish during maintenance")
        if "".join(text).strip() != message:
            raise SystemExit("Maintenance interrupted the stream")
    print("Completed the admitted stream while new requests were paused.")


def check_controller_outage(origin, env, opts):
    """Start just the web process after the lab has stopped its controller."""
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "unified_web.app:app",
        "--host",
        HOST,
        "--port",
        env["APP_PORT"],
        "--no-access-log",
        "--no-proxy-headers",
    ]
    with (
        service(command, env=env, **opts) as web,
        httpx.Client(base_url=origin, trust_env=False, timeout=6) as client,
    ):
        wait_for(web, lambda: client.get("/servingz").status_code == 200)
        if client.get("/readyz").status_code != 503:
            raise SystemExit("Controller outage missing from full readiness")
        message = "controller offline"
        result = client.post(
            "/inf/v1/chat/completions",
            headers={"Authorization": "Bearer " + env["INFERIA_SERVING_LAB_KEY"]},
            json={
                "model": "lab-model",
                "max_tokens": 32,
                "messages": [{"role": "user", "content": message}],
            },
        )
        result.raise_for_status()
        if result.json()["choices"][0]["message"]["content"].strip() != message:
            raise SystemExit("Existing service unavailable during controller outage")
    print("Existing deployment served a request with the controller offline.")


def launch(path, env, cli, opts, *, expected, keep_open, services=()):
    origin = f"http://{HOST}:{env['APP_PORT']}"
    assets = dashboard(path)
    offers = yaml.safe_load((ROOT / "plugins/hosted/models.example.yaml").read_text())
    # Leave space for output within the simulator's 1,024-token context.
    for offer in offers:
        offer["max_input_tokens"] = min(
            offer["max_input_tokens"], 1024 - offer["max_output_tokens"]
        )
    catalog = path / "offers.yaml"
    candidate = "INFERIA_SERVING_LAB_CANDIDATE" in env
    if candidate:
        # Some kernels time out rather than refuse a reserved port.
        env["UPSTREAM_HTTP_CONNECT_TIMEOUT_SECONDS"] = "1"
        offers[0].update(
            deployment="lab-offline",
            service_key_env="INFERIA_SERVING_LAB_OFFLINE",
            fallback={"deployment": "lab-model", "service_key_env": "INFERIA_SERVING_LAB_KEY",
                      "channel": "distributor"},
        )
        offers[0]["candidate"] = {
            "deployment": "lab-candidate", "service_key_env": "INFERIA_SERVING_LAB_CANDIDATE",
            "channel": "public", "percent": 100,
        }
    catalog.write_text(yaml.safe_dump(offers + list(services)))
    env.update(
        INFERIA_DASHBOARD_DIR=str(assets),
        INFERIA_BOOTSTRAP_MODE="verify",
        INFERIA_EXTENSIONS="hosted",
        INFERIA_HOSTED_ENABLED="true",
        INFERIA_HOSTED_SIGNUP_MODE="public",
        INFERIA_HOSTED_MODELS_FILE=str(catalog),
        INFERIA_SERVING_LAB_KEY=(path / "key").read_text(),
    )
    subprocess.run(
        [cli, "write-dashboard-config", "--dashboard-dir", assets],
        env=env,
        check=True,
        **opts,
    )
    for _ in range(2):
        subprocess.run([cli, "migrate"], env=env, check=True, **opts)
    binary = None if keep_open else os.environ.get("INFERIA_LAB_WORKER_BINARY")
    if binary:
        # Exercise a staged model without contacting an external registry.
        env["INFERIA_MODEL_EGRESS"] = "false"
    if not keep_open:
        check_controller_outage(origin, env, opts)
        expected += 1
        asyncio.run(reconcile(env, expected))
    with (
        service([cli, "start"], env=env, **opts) as web,
        httpx.Client(base_url=origin + "/api", trust_env=False, timeout=10) as client,
    ):
        wait_for(web, lambda: client.get(origin + "/readyz").status_code == 200)
        for route in ("/", "/config.js", "/api/hosted/", "/api/hosted/catalog"):
            client.get(origin + route).raise_for_status()
        for name in ("index.html", "style.css", "app.js", "logo.svg"):
            source = ROOT / "plugins/hosted/inferia_hosted/static" / name
            route = "/hosted/" + ("" if name == "index.html" else name)
            if client.get(route).content != source.read_bytes():
                raise SystemExit(
                    f"Stale portal asset {name}. Rebuild the hosted package."
                )
        if client.get("/hosted/v1/models").status_code != 401:
            raise SystemExit("Expected hosted authentication before model access")
        sign_in(client, env)
        if not keep_open:
            from scripts.smoke.worker import check_worker

            check_worker(client, env, path)
        for prefix in ("/v1", "/v1/deployment"):
            api(
                client,
                "GET",
                prefix + "/provider/resources",
                params={"provider": "managed"},
            )
        secret = enroll_operator(client)
        password = gen_password()
        customer = provision(client, origin, "customer", password, candidate=candidate)
        partner = provision(client, origin, "distributor", None)
        from scripts.smoke.distribution import verify_channels, verify_invitations

        verify_channels(client)
        if candidate:
            metrics = client.get(origin + "/inf/metrics")
            metrics.raise_for_status()
            from prometheus_client.parser import text_string_to_metric_families

            routed = [
                sample.value for family in text_string_to_metric_families(metrics.text)
                for sample in family.samples
                if sample.name == "inferia_hosted_chat_failovers_total"
                and sample.labels == {"audience": "distributor", "model": "lab-model", "reason": "connect"}
            ]
            if routed != [1]:
                raise SystemExit("Expected exactly one failover before the distributor stream")
            print("Verified distributor failover after connection failure and one charge.")
        if not keep_open:
            verify_invitations(client)
        marker = Path(env["INFERIA_MAINTENANCE_FILE"])
        try:
            drain(client, origin, marker, env["INFERIA_SERVING_LAB_KEY"])
            expected += 3  # customer, distributor and the admitted stream
            asyncio.run(reconcile(env, expected))
            check_restore(path, env, opts)
        finally:
            marker.unlink(missing_ok=True)
        wait_for(web, lambda: client.get(origin + "/readyz").status_code == 200)
        print("Verified maintenance and recovery.")
        if binary:
            from scripts.smoke.worker_process import check_process

            check_process(client, env, path, binary, expected + 2)
        from scripts.smoke.multi_model import check_voice, compare

        primary = compare(client, origin)
        pool_id = json.loads((path / "approved.json").read_text())["recipes"][0][
            "pool_id"
        ]
        page = api(
            client,
            "GET",
            "/v1/deployment/deployments",
            params={"pool_id": pool_id, "limit": 25},
        )
        if page["total"] != 1 or [d["model_name"] for d in page["deployments"]] != [
            "lab-model"
        ]:
            raise SystemExit(
                "Pool displayed deployments from outside the selected pool"
            )
        print("Verified the pool directory excludes standalone endpoints.")
        if not keep_open:
            from scripts.smoke.site import check_site

            print(
                json.dumps(
                    asyncio.run(
                        check_site(
                            origin,
                            "lab-model",
                            env["INFERIA_SERVING_LAB_KEY"],
                            echo=True,
                        )
                    )
                )
            )
            check_voice(client, origin, primary)
            from scripts.smoke.fixed_services import check_services
            from scripts.smoke.distribution import verify_partner_models

            check_services(client, origin, customer, partner)
            verify_partner_models(client)
            return
        # Only this disposable test account keeps a local software authenticator.
        code = path / "code.py"
        with os.fdopen(
            os.open(code, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as file:
            file.write(f"import pyotp\nprint(pyotp.TOTP({secret!r}).now())\n")
        login = path / "sign-in.txt"
        with os.fdopen(
            os.open(login, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as file:
            file.write(
                f"Temporary local preview only. Stop with Ctrl+C or kill -TERM {os.getpid()}\n\n"
                f"Operator  {origin}/\n{EMAIL}\n{env['SUPERADMIN_PASSWORD']}\n"
                f'Get a fresh six-digit code in Terminal with\n"{sys.executable}" "{code}"\n\n'
                f"Customer  {origin}/api/hosted/\ncustomer@example.com\n{password}\n\n"
                f"Customer API key\n{customer}\n\nDistributor API key\n{partner}\n"
            )
        print(
            f"Dashboard  {origin}/\nPortal     {origin}/api/hosted/\nLocal credentials  {login}"
        )
        print("Press Ctrl+C to stop and erase the temporary installation.", flush=True)
        raise SystemExit(f"Preview stopped unexpectedly with status {web.wait()}")
