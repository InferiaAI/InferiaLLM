"""Connect the local llm-d echo simulator using only documented operator APIs.

The first invocation prints the org ID for the endpoint catalog. The second
creates a pool, deployment and scoped key on the local lab installation.
"""

import argparse
import getpass
import json
import os
import time
from pathlib import Path

import httpx


def api(client, method, path, **params):
    response = client.request(method, path, **params)
    if response.is_error:
        raise SystemExit(
            f"{method} {path} failed ({response.status_code}). Check the private gateway log."
        )
    return response.json()


def attach(client, org, name, key_file, recipe_file=None):
    if key_file.exists():
        raise SystemExit(
            "Use a new path for the key. Existing files are never replaced."
        )
    pool = api(
        client,
        "POST",
        "/v1/deployment/createpool",
        json={
            "pool_name": name,
            "owner_id": org,
            "owner_type": "organization",
            "provider": "managed",
            "allowed_gpu_types": ["rack-1"],
            "gpu_count": 1,
            "provider_pool_id": "rack-1",
            "is_dedicated": True,
            "max_cost_per_hour": 0,
            "scheduling_policy_json": "{}",
            "max_nodes": 1,
        },
    )
    print("Pool", pool["pool_id"])
    if recipe_file is not None:
        recipe = {
            "id": "echo",
            "name": "Echo · routing test",
            "model": "lab-model",
            "revision": "sim-1",
            "provider": "managed",
            "source": "endpoint",
            "engine": "vllm",
            "pool_id": pool["pool_id"],
            "gpu_per_replica": 1,
        }
        with recipe_file.open("x") as file:
            json.dump({"version": 1, "recipes": [recipe]}, file)
        (reviewed,) = api(
            client, "GET", "/v1/deployment/recipes", params={"pool_id": pool["pool_id"]}
        )["recipes"]
        launch = {
            "model_name": name,
            "pool_id": pool["pool_id"],
            "recipe_id": reviewed["id"],
            "digest": reviewed["digest"],
        }
        route = "/v1/deployment/deploy-recipe"
        if client.post(route, json={**launch, "digest": "0" * 64}).status_code != 409:
            raise SystemExit("A stale recipe was not rejected")
        deployment = api(client, "POST", route, json=launch)
    else:
        deployment = api(
            client,
            "POST",
            "/v1/deployment/deploy",
            json={
                "model_name": name,
                "inference_model": "lab-model",
                "model_version": "1",
                "engine": "vllm",
                "replicas": 1,
                "gpu_per_replica": 1,
                "configuration": {},
                "pool_id": pool["pool_id"],
            },
        )
    deployment_id = deployment["deployment_id"]
    print("Deployment", deployment_id)
    for _ in range(30):
        status = api(client, "GET", f"/v1/deployment/status/{deployment_id}")
        if status["state"] == "RUNNING":
            if (
                recipe_file
                and status["configuration"].get("approved_recipe") != reviewed
            ):
                raise SystemExit("Deployed recipe differs from the reviewed settings")
            break
        if status["state"] == "FAILED":
            raise SystemExit(
                "Deployment failed. Check the catalog, model and simulator health."
            )
        time.sleep(1)
    else:
        raise SystemExit(
            "Timed out waiting for RUNNING. Review the deployment in the dashboard."
        )
    with os.fdopen(
        os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as output:
        key = api(
            client,
            "POST",
            "/management/api-keys",
            json={
                "name": f"{name}-probe",
                "deployment_id": deployment_id,
            },
        )
        output.write(key["secret_key"])
    print("Scoped key saved to", key_file)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--email", required=True)
    parser.add_argument("--attach", type=Path, metavar="NEW_KEY_FILE")
    parser.add_argument("--name", default="lab-model")
    args = parser.parse_args()
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}/api", trust_env=False, timeout=20
    ) as client:
        credentials = {
            "username": args.email,
            "password": os.getenv("INFERIA_LAB_PASSWORD")
            or getpass.getpass("Local operator password: "),
        }
        response = client.post("/auth/login", json=credentials)
        if (
            response.status_code == 403
            and response.json().get("detail") == "TOTP_REQUIRED"
        ):
            credentials["totp_code"] = getpass.getpass("Verification code: ").strip()
            response = client.post("/auth/login", json=credentials)
        if response.is_error:
            raise SystemExit(f"Operator sign-in failed ({response.status_code})")
        token = response.json()
        if not token.get("access_token"):
            raise SystemExit(
                "The operator must have a local session. Use the dashboard for SSO."
            )
        client.headers["Authorization"] = "Bearer " + token["access_token"]
        org = api(client, "GET", "/auth/me")["org_id"]
        if not org:
            raise SystemExit("Choose an organization first.")
        print("Organization", org)
        if args.attach:
            attach(client, org, args.name, args.attach)


if __name__ == "__main__":
    main()
