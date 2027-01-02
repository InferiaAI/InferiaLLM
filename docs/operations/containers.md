# Run the control plane with Compose

The default stack starts one unified app, PostgreSQL and Redis. Both published listeners bind to host loopback by default. Inference engines run on your workers or at a configured provider. This single-host deployment needs its own backup and recovery plan.

Use the checkout that matches your [release](https://github.com/InferiaAI/InferiaLLM/releases). Run these commands from its root on a Linux host with Docker Compose, Python 3 and curl. Choose one installation method. Replace the example URL with the private address operators will visit.

## Install the released core

For a worker fleet or an existing model server, use the published Linux amd64 image with Compose 2.24.4 or newer. Copy the console digest from your [release](https://github.com/InferiaAI/InferiaLLM/releases) or [publication summary](https://github.com/InferiaAI/InferiaLLM/actions/workflows/publish.yml). Replace `CONSOLE_DIGEST` below with the 64 hexadecimal characters after `@sha256:`. Use the same release for the worker.

```bash
image=ghcr.io/inferiaai/inferiallm@sha256:CONSOLE_DIGEST
./setup.sh --yes --public-url https://inference.example.com --image "$image" \
  --worker-image ghcr.io/inferiaai/inferiallm-worker --worker-image-tag 0.2.1
docker compose config --images
curl --fail --show-error -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/readyz
```

Confirm the console digest matches and readiness returns HTTP 200. Setup saves the image and [Compose override](../../deploy/compose.release.yaml) in `.env`. Run `./setup.sh` to start it again. After the [upgrade checks](#upgrade-checks), select a new digest with `./setup.sh --image "$image"`. This preserves credentials. [Install the matching worker](../../apps/worker/README.md#connect-a-gpu-host) on each GPU server.

## Build with optional features

For the customer portal, managed pools, Kubernetes or cloud adapters, use BuildKit and [select the features](#choose-whats-installed) in the generated file before building. To switch from a released image, remove `INFERIA_APP_IMAGE` and the `:deploy/compose.release.yaml` entry in `COMPOSE_FILE` first.

```bash
./setup.sh --no-up --yes --public-url https://inference.example.com
# Select features in .env before continuing.
docker compose config --quiet
docker compose config --services
./setup.sh --build
```

## Sign in and protect settings

Read `SUPERADMIN_PASSWORD` privately from the generated environment file, save it securely and rotate it after first login. Protect `.env`, the model cache and any state volumes. Restrict access to the published app port and put TLS and access controls on the public ingress. If you use `--env-file PATH`, keep passing it to setup. For direct Compose commands set `INFERIA_ENV_FILE` to the same absolute path and pass `--env-file "$INFERIA_ENV_FILE"`. A plain `docker compose config` may print secrets.

For a source upgrade, run `./setup.sh --build` with the existing file. Use `--force` only when regenerating settings. It rotates the session signing key and internal API key, so users must sign in again and services must restart together. It keeps database credentials, worker identities, compute providers, enabled plugins and custom settings. Explicit setup options replace their corresponding settings. A new public URL updates addresses previously derived from the old origin. Review any custom addresses separately.

Keep one assignment per line. Setup preserves existing quoting and stops before replacing a file it cannot safely read. Changing bootstrap credentials does not reset an existing user’s password.

## Publish only the ports you need

| Listener | Default host address | Configuration |
| --- | --- | --- |
| Dashboard, APIs, model mirror and readiness | `127.0.0.1:8000` | `APP_BIND_ADDRESS` and `APP_PORT` |
| Orchestration CLI | `127.0.0.1:8080` | `HTTP_PORT` changes the port on both sides of the mapping. Keep it on loopback. |
| PostgreSQL and Redis | No host ports | The app reaches them on the Compose network. |

A reverse proxy on the host can use `http://127.0.0.1:8000`. A proxy attached to the same Compose network can use `http://app:8000`. When the proxy runs on a separate host, choose a private IP assigned to the InferiaLLM host, restrict firewall access to the proxy and update `.env`. For example, replace the sample address below with that interface's IP.

```dotenv
APP_BIND_ADDRESS=192.0.2.12
APP_PORT=18000
HTTP_PORT=18080
```

Run `./setup.sh` again to recreate the service. Point the proxy at `http://192.0.2.12:18000`. Use distinct listener ports and set the same `HTTP_PORT` in the local CLI environment. `APP_BIND_ADDRESS` accepts a single raw IPv4 or IPv6 address on hosts that support the selected address family. Wildcards such as `0.0.0.0` publish the entire unified app on every IPv4 interface. A public URL supplied to setup configures browser and worker URLs independently of the bind address.

## Check readiness and drain traffic

The Compose probe checks `GET /readyz` on container loopback at `APP_PORT` every ten seconds. Setup checks the published address. Both require HTTP 200. Use that same path for a private load balancer's readiness check. It returns 503 when PostgreSQL, Redis or orchestration is unavailable. Check `/livez` for process liveness and `/api/health` for the gateway route.

Before maintenance, remove the instance from the load balancer and wait for active streams to finish. Compose allows the app `APP_STOP_GRACE_PERIOD=120s` to exit. This covers the supervisor's 110-second shutdown window. A longer Docker grace period alone cannot keep a stream alive beyond that window. Drain long requests before stopping the service. A single app instance will have downtime during replacement.

Redis persists streams and pending consumer state in the named `redisdata` volume using an append-only file and `appendfsync everysec`. A sudden host failure can lose recent writes. Monitor disk use, back up persistent data, and test recovery before relying on the queue. For high availability, plan independent PostgreSQL and Redis failover and a [cluster deployment](kubernetes.md) for GPU replicas.

## Choose what's installed

Edit the generated `.env`. Set image options before rebuilding with `./setup.sh --build`. Build arguments contain only names and flags. Runtime provider IDs select the installed adapters to load. Combine multiple choices in each setting with commas.

| Use case | Image setting | Runtime setting |
| --- | --- | --- |
| Self-hosted workers | Defaults | `INFERIA_COMPUTE_PROVIDERS=worker` |
| [Kubernetes](kubernetes.md) | `INFERIA_BUILD_EXTRAS=k8s` | `INFERIA_COMPUTE_PROVIDERS=worker,k8s` |
| [Individual model endpoint](enterprise.md#existing-model-server) | Defaults | Register its address and approve the exact private host if needed. |
| [Operator-managed endpoint pools](../../src/orchestration/ADAPTERS.md#attach-a-model-service) | `INFERIA_BUILD_PLUGINS=managed-endpoints` | `INFERIA_COMPUTE_PROVIDERS=worker,managed` and `INFERIA_ENDPOINTS_FILE` |
| [Public portal and distributors](distribution.md) | `INFERIA_BUILD_PLUGINS=hosted` | `INFERIA_HOSTED_ENABLED=true`, `INFERIA_HOSTED_MODELS_FILE` and serving secrets |
| AWS provisioning | `INFERIA_BUILD_EXTRAS=aws` | Add `aws` to `INFERIA_COMPUTE_PROVIDERS` and configure credentials and a [published worker image](../../apps/worker/README.md#publish-a-worker-image) |
| Existing GCP, Azure or other cloud hosts | Defaults | Configure [worker sites](../../src/orchestration/ADAPTERS.md#use-your-own-hosts). The optional GCP and Azure SDKs do not enable AWS-style node provisioning. |
| [Nosana plugin](../../plugins/nosana/README.md) | `INFERIA_WITH_NOSANA=1` | Add `nosana` to `INFERIA_COMPUTE_PROVIDERS` and configure credentials. |

`all-providers` installs the Kubernetes and three cloud SDKs. The Pulumi CLI is installed only with cloud extras. The dashboard builds in a separate Node stage. Only the optional Nosana image includes Node.js at runtime. The standard image and Python package omit the Nosana adapter and service. The old setting `INFERIA_WITH_DEPIN` still works when `INFERIA_WITH_NOSANA` is unset. Rebuild after removing optional dependencies to reduce the installed footprint.

### Keep local kind access across rebuilds

Run `./setup.sh --k8s` once for an existing local kind cluster, including GPU installations created with an older setup script. Select a specific cluster with `./setup.sh --k8s-cluster NAME`. New installations using `deploy/gpu-kind.sh` do this automatically. The `--no-up` option only prepares the image settings.

Setup adds [the kind override](../../deploy/compose.kind.yaml) to `COMPOSE_FILE` in the deployment environment. Only the app joins the external `kind` network. Before startup a single-use container writes the internal kubeconfig as the app user with mode `0600` in the `kind-config` volume. The running app mounts it read-only. Treat this volume as a cluster credential.

From the repository root, rebuild and verify access to the selected cluster.

```bash
docker compose up -d --build app
docker compose exec -T app python -c 'from kubernetes import client, config; config.load_kube_config(); print([node.metadata.name for node in client.CoreV1Api().list_node(_request_timeout=10).items])'
```

An explicit `-f` list overrides `COMPOSE_FILE`. Include `-f deploy/compose.kind.yaml` after the base file when supplying files manually. Rerun setup with `--k8s-cluster NAME` after the cluster or credentials change, after removing volumes, or when regenerating the environment with `--force`. Setup uses Docker DNS for `K8S_NODEPORT_HOST`, so new deployments survive node IP changes. Reprovision older deployments that stored an IP, then remove stale kind addresses from `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. For production, use a scoped service account and follow the [cluster guide](kubernetes.md#external-control-planes).

For EC2, setup adds [the SSH override](../../deploy/compose.aws.yaml) when the AWS adapter is enabled and a public key file exists at `INFERIA_SSH_AUTHORIZED_KEYS_FILE` or `./.ssh/authorized_keys`. With direct Compose, pass `-f docker-compose.yml -f deploy/compose.aws.yaml` to include this mount. Only use public keys.

## Mount plugin configuration

For example, to attach existing services and offer selected models to customers, set the following values in `.env` after preparing the catalogs and serving credentials.

```dotenv
INFERIA_BUILD_PLUGINS=managed-endpoints,hosted
INFERIA_COMPUTE_PROVIDERS=worker,managed
INFERIA_ENDPOINTS_FILE=/etc/inferia/endpoints.yaml
INFERIA_EXTENSIONS=hosted
INFERIA_HOSTED_ENABLED=true
INFERIA_HOSTED_MODELS_FILE=/etc/inferia/recipes/hosted.yaml
INFERIA_HOSTED_PUBLIC_ORIGIN=https://inference.example.com
```

Set `INFERIA_EXTENSIONS=hosted` to select only the hosted extension. Leaving `INFERIA_EXTENSIONS` unset allows automatic discovery. An explicitly empty `INFERIA_EXTENSIONS=` disables all extensions. Compute adapters use the separate `INFERIA_COMPUTE_PROVIDERS` setting.

Adapt [the endpoints example](../../plugins/managed-endpoints/example.yaml) at `/etc/inferia/endpoints.yaml` on the host. The managed endpoint origin must be reachable from the app. Loopback points to the app container. Use an HTTPS origin without a path for external services.

Copy [the hosted catalog](../../plugins/hosted/models.example.yaml) to `deploy/recipes/hosted.yaml` in your deployment directory. Compose mounts that directory read-only. Replace the lab model, region, limits and prices. Use the deployment's scoped serving key in the named environment variable. Replace the example public origin with the separate HTTPS host for customers. The catalog holds no keys.

Create a private Compose override such as `/etc/inferia/catalogs.yaml` and ensure the files are readable by UID 10001.

```yaml
services:
  app:
    volumes:
      - /etc/inferia/endpoints.yaml:/etc/inferia/endpoints.yaml:ro
```

Use both files for each Compose operation on this installation.

```bash
docker compose -f docker-compose.yml -f /etc/inferia/catalogs.yaml up -d --build
docker compose -f docker-compose.yml -f /etc/inferia/catalogs.yaml logs --tail=80 app
```

Confirm the extension migrations and test authorization before opening public ingress. The [distribution guide](distribution.md) covers access controls and reconciliation.

## Optional services

To use Envoy for worker requests, set `COMPOSE_PROFILES=envoy` and `ENVOY_URL=http://front-envoy:10000`. Run `docker compose build front-envoy` to include the [proxy configuration](../../envoy/envoy.yaml) and pinned runtime, then run `./setup.sh`. This keeps the console image unchanged. Compose sets the discovery address from `HTTP_PORT` and keeps the proxy listener inside the Compose network. Send clients to the gateway. Review [gateway routing](gateway-routing.md) before switching traffic. Remove `ENVOY_URL` when disabling Envoy.

## Qwen4 on a single host

The [Qwen4 quick start](qwen4.md) adds a separate [vLLM server](../../deploy/compose.qwen4.yaml) to a Compose installation. It uses the [H200 text example](https://recipes.vllm.ai/Qwen/Qwen4-35B-A3B?hardware=h200&variant=bf16&features=text_only&frontend=python) with short answers enabled. Only the app joins the model network. Leave `EXTERNAL_PROXY_URL` empty. This server uses the GPU directly. Do not also assign that GPU to a worker.

The model server has no login. The example allows the host name `qwen4` for the whole installation. Use it only where the people who can register endpoints are trusted. For a shared service, [use an authenticated HTTPS endpoint](gateway-routing.md) and limit who can reach it.

Leave `COMPOSE_FILE=docker-compose.yml:deploy/compose.qwen4.yaml` in the generated `.env` while the example is in use. Keep a copy before regenerating the file. To verify the connection from the app, run

```sh
docker compose exec -T app python -c 'import json, urllib.request as u; print([m["id"] for m in json.load(u.urlopen("http://qwen4:8000/v1/models", timeout=5))["data"]])'
```

Expect `qwen4-35b-a3b`. If the first download takes longer than an hour, check the logs, free space and access to Hugging Face. Check the driver against the [serving image](https://github.com/vllm-project/vllm/releases/tag/v0.36.0). Test a real prompt before granting access. Registering an endpoint alone does not verify the model.

To stop serving, drain requests, remove the example deployment from the dashboard and run `docker compose stop qwen4` followed by `docker compose rm qwen4`. Remove the Qwen4 file from `COMPOSE_FILE` and run `./setup.sh` to restore the app's original network and host permissions. The downloaded weights stay in the `qwen4-cache` volume.

## Choose PostgreSQL before the first start

Compose uses a pinned PostgreSQL 15 image by default. Existing installations should keep their original PostgreSQL major version. Both supported images use the same `pgdata` volume with `PGDATA=/var/lib/postgresql/data`.

For PostgreSQL 19 on **a new site with no existing data**, add the pinned release to the generated environment file once, before starting the stack.

```bash
./setup.sh --no-up --yes --public-url https://inference.example.com
cat deploy/postgres19.env >> .env
docker compose config --images
./setup.sh --build
```

Keep this setting when updating the site. Setup preserves it across `--force`. To apply a newer 19 image pin, replace the existing `INFERIA_POSTGRES_RELEASE` line with the updated line from `deploy/postgres19.env`.

Changing the image cannot upgrade a database. To move from 15 to 19, stop writes, back up the database and keys, and [restore a logical dump into a separate cluster](https://www.postgresql.org/docs/current/upgrading.html) with the original application credentials and encryption keys. Verify data, application readiness and a model request before switching traffic. Retain the original volume and configuration for rollback. Never use `--reset-db` to upgrade.

## Upgrade checks

Back up PostgreSQL, Redis, encryption keys and Pulumi state before upgrading. If the previous Redis container used an anonymous volume, drain pending work or migrate its data before switching to `redisdata`. The new named volume starts empty. `./setup.sh --reset-db` removes all stack volumes, including Redis and Pulumi state.

The app runs as UID 10001. Ensure existing model and Pulumi volumes allow writes by that identity. The entrypoint probes the configured database, initializes a missing schema and migrates an existing one. A denied or unreachable database stops startup. Inspect the app logs and compare `DATABASE_URL` to the credentials for the existing PostgreSQL volume. Keep the original credentials when reusing data.

Check `docker compose ps`, `curl -fsS http://127.0.0.1:8000/readyz` (adjust the address and port), and a request through a deployed model before directing traffic to a new image.
