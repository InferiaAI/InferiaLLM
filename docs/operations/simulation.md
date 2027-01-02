# GPU-free serving lab

Use [llm-d-inference-sim](https://github.com/llm-d/llm-d-inference-sim) to test the serving path before scheduling GPU time. It echoes a unique message with configurable timing. Choose the release check for installation and billing, or the [four-worker test](#test-a-four-node-kubernetes-fleet) for routing, scaling and failure recovery. Measure model quality and GPU throughput on the target hardware.

## Test a release

Use a private Linux x86-64 or ARM64 host. You need Git, the GitHub CLI, Docker, curl, uv, Redis and the PostgreSQL 17 server and client tools. Run as a regular user. Leave loopback ports 58180 and 19000 free. On macOS, install Go as well. The script builds the worker from the same tag because the published binaries run on Linux.

Download a matching checkout and [release](https://github.com/InferiaAI/InferiaLLM/releases) into a new directory. Check every file before running the test.

```sh
git clone --depth 1 --branch v0.2.2 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
gh release download "$(git describe --tags --exact-match)" --dir downloads
(cd downloads && shasum -a 256 -c SHA256SUMS) &&
  scripts/smoke/release.sh downloads
```

On Linux you can use `sha256sum -c SHA256SUMS` instead of `shasum -a 256 -c SHA256SUMS`. If PostgreSQL tools are missing, add the directory printed by `pg_config --bindir` to `PATH`.

The check installs the core, customer portal and managed endpoint packages with the locked dependencies. It starts an empty database, Redis and the simulator. It sends 150 streams through an existing model endpoint. Separately, the worker reports two simulated GPUs, imports a test model, starts a two-GPU copy and serves the same key before and after a worker restart. The test checks key revocation, customer and distributor charges, maintenance and backup recovery. It stops the services and removes the temporary installation on exit.

To explore the [dashboard and portal](#explore-the-dashboard), run `scripts/smoke/release.sh downloads --preview`. This mode leaves an existing model endpoint running until you press Ctrl+C. The temporary worker pool is only used by the automated test.

## Test a four-node Kubernetes fleet

Run the [fleet test](../../deploy/k8s/lab/smoke.sh) from a checkout containing the script. Use a dedicated Docker host, an unprivileged shell and a free loopback port 58180. The test uses a temporary Kubernetes configuration and deletes its own cluster on exit. It needs registry access. No GPU, model weights or cloud credentials are required.

The reference machine used 12 CPUs and 8 GiB for Docker. Install kind 0.33.0, kubectl 1.36, Helm 3.22, curl, OpenSSL, uv, PostgreSQL server tools and Redis. Run from the repository root.

```sh
uv sync --locked --no-default-groups --python 3.12 --package inferiallm --extra k8s --package inferia-managed-endpoints
uv run --no-sync bash deploy/k8s/lab/smoke.sh
```

The test starts one control plane and four workers. Each worker advertises one simulated GPU. Inferia provisions the model through its Kubernetes adapter. A test wrapper translates the engine command to the simulator. Four local gateway processes share PostgreSQL and Redis and reach the in-cluster llm-d router through a port forward.

For repeat runs on a slow connection, set `INFERIA_LAB_ARTIFACTS` to a directory containing `keda.tgz`, `router.tgz` and `pool.yaml` from the URLs in the script. The installer verifies each checksum and downloads missing files. Container images still need registry access or a preloaded cache.

| Check | What to look for |
| --- | --- |
| Cached prompts | Seed 48 different prefixes on each of two copies, bypassing the router. Send 96 new follow-ups through the router. At least 80% of prompt tokens must come from cache. Unique prompts must have zero hits. Compare median time to first text in the two reports. |
| Demand | Send 80 streams per second for 150 seconds, half with reusable prefixes. KEDA must grow the service from two to four ready copies on separate workers. A request for a fifth GPU must fail the quota check. |
| Maintenance | Block new placements on one worker and evict its serving pod. Kubernetes must reject a second eviction. Reopen the worker and wait for a replacement while requests continue. |
| Recovery | Each client must receive the right text, usage and stream ending. First text must arrive within two seconds at p99. The test requires all scheduled requests to finish and two copies to remain after traffic stops. Check totals against the gateway logs, daily usage and Redis. |

For a separate failure drill, run

```sh
uv run --no-sync bash deploy/k8s/lab/smoke.sh --seconds 180 --rps 80 --crash
```

This also stops one simulator process without a drain. A stream already generating text can break. The drill allows up to 1% interrupted requests per client only around the stop. It reports every interruption, checks partial token estimates separately and requires the process to restart. It then stops Prometheus and checks that all four copies stay ready for 45 seconds after the autoscaler detects missing data. Scaling down may resume once monitoring returns.

Use a multiple of four for `--rps`. At 80 requests per second, eight clients send 10 requests per second each to four gateways. A `scheduler_lag` or `client_capacity` error means the generator missed a scheduled start. An HTTP 429 means the service refused a request. Both fail the test. A rate too low to trigger scaling also fails. Keep these results separate from GPU sizing, host or zone loss, and high availability tests of your own gateway, router and databases.

### Reference results

On 2 January 2027 we tested [the changes in #506](https://github.com/InferiaAI/InferiaLLM/pull/506) on one host with four simulated GPU workers. The simulator echoes text. No model weights were loaded. Use these results to check the test procedure and [benchmark real hardware separately](load-testing.md).

| Exercise | Observed behavior |
| --- | --- |
| Drain one worker | At 80 requests per second for 150 seconds, all 12,000 streams completed. |
| Stop a serving process | At the same rate over 180 seconds, 14,398 of 14,400 streams completed. One request returned 502 before text and one stream broke after it started. The simulator was ready again after 14.2 seconds. |
| Scale with demand | Ready copies rose from two to four and returned to two after load subsided. A fifth GPU exceeded the quota. |
| Check the llm-d route separately | Across 96 requests per group, unique prompts reused no tokens. Follow-ups reused 6,144 of 6,912 input tokens (88.9%). Median time to first text was 57.60 ms for unique prompts and 25.02 ms for follow-ups. |

At 120 requests per second the load generator missed scheduled starts. That run cannot establish the service's throughput limit.

## Run from source

Start the simulator first, then choose the disposable lab or an existing private installation. They use loopback deliberately. A container's own loopback interface does not reach the host. For a containerized app use a trusted HTTPS service origin reachable from inside the app.

Start the simulator in one terminal.

```sh
docker run --rm -p 127.0.0.1:58180:58180 ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617 \
  --model lab-model --port 58180 --mode echo --max-num-seqs 128 \
  --time-to-first-token 20ms --inter-token-latency 5ms
```

Confirm `curl --fail http://127.0.0.1:58180/v1/models` lists `lab-model`.

### Interactive preview

Start the simulator above. Use an unprivileged shell with Python 3.12, uv, Node 22.18 or later in the 22.x series, Redis and PostgreSQL 17 tools on the path. Check for `initdb`, `postgres`, `createdb`, `pg_dump`, `pg_restore`, `psql` and `redis-server`. From the repository root run

```sh
uv sync --locked --package inferiallm --package inferia-managed-endpoints --package inferia-hosted
(cd apps/dashboard && npm ci && npm run build)
uv run --no-sync python -u -m scripts.smoke.lab --preview --port 8000
```

The lab needs a free loopback port. Omit `--port 8000` to choose one automatically. Wait for the printed dashboard URL. The command runs migrations twice, checks account access and usage, tests a stream during maintenance and restores a backup into a separate database.

For an automated check, run `make smoke-local` in place of the last command. It uses `--check-preview` to test the preview and exit. It also takes the controller offline while serving a deployed model, checks a worker pool, rejects a reused token, exercises signup restrictions and runs the [site probe](site.md). Both modes verify the customer and distributor reports against the ledger.

The preview also lists seven fixed-price services. They return fixed text for a page, a word-overlap ranking, a test vector, a short transcript, silence, color bars and a four-second black clip. The automated check runs all seven through the real gateway and credit ledger, polls a queued video, rejects duplicates and checks the partner can see only the published subset. It sends customer chat to a candidate and deliberately interrupts the distributor’s primary connection before generation. It verifies that the backup serves the stream for one charge. It submits a video job twice with one request ID, checks account isolation and retrieves the result twice for one charge. This tests delivery and billing. Measure output quality and capacity separately with real models.

To exercise the native worker too, build the binary with the repository's Go toolchain and pass its absolute path to the disposable lab.

```sh
worker_dir=$(mktemp -d)
(cd apps/worker && CGO_ENABLED=0 go build -mod=readonly -trimpath -o "$worker_dir/worker" ./cmd/worker)
INFERIA_LAB_WORKER_BINARY="$worker_dir/worker" uv run --no-sync python -m scripts.smoke.lab --check-preview --phases 5x5,10x10,5x5 --p99-ms 2000
```

This uses the real worker and control channel. The fixture supplies GPU inventory and answers Docker calls on loopback. It checks the requested devices, model revision and settings, then forwards the worker's test requests to llm-d. Port 19000 must be free. No weights are downloaded and no GPU engine runs.

### Explore the dashboard

1. Open the private `sign-in.txt` file in the printed temporary directory. It contains disposable accounts and keys. Keep it out of screenshots and logs. Use the operator credentials at [the dashboard](http://127.0.0.1:8000/dashboard). Run the command in that file to get the current six-digit verification code.
2. Open **Deployments → New deployment → Deploy a recipe** and select the lab pool. Review the `echo` recipe for `lab-model`. The lab already deployed it. Return to **Overview → Try model**. Send a short message to `lab-model`. The reply should repeat it. Refresh **Overview** and verify the request count increased.
3. Open [the customer portal](http://127.0.0.1:8000/api/hosted/) and sign in with the temporary customer account to see its balance and first request. New signups start with zero credit. The two funded lab accounts use simulated funds.
4. Optionally run `node scripts/smoke/portal.mjs /path/to/sign-in.txt` while the preview is active. This requires Chrome and the Playwright Node package available locally or via `NODE_PATH`. It signs up a new customer, replaces the key, checks mobile and desktop layouts and reconciles a simulated paid request against the funded account.
5. Stop the lab with Ctrl+C. This removes the temporary installation, including its database, credentials and local authenticator. Stop the simulator separately. Never expose this installation or reuse its test keys.

### Disposable lab

Use Python 3.12 and uv 0.13.8. Put the PostgreSQL server tools (`initdb` and `postgres`) and `redis-server` on your PATH. Run as an unprivileged user in a clean checkout. In another terminal, from the repository root, run

```sh
uv sync --locked --package inferiallm --package inferia-managed-endpoints
uv run --no-sync python -u -m scripts.smoke.lab
uv run --no-sync python -u -m scripts.smoke.lab --phases 20x5,50x60,100x120,50x30 --p99-ms 500
```

Each invocation starts an empty PostgreSQL cluster, a password-protected Redis instance and the app on separate loopback ports. It generates temporary credentials, applies the schema, sets an organization allowance for the scheduled traffic, creates the binding and key, and checks the echoed streams. A successful run also verifies logs, daily usage, Redis totals and a dashboard summary over a separate read-only connection to the test database. The [lab script](../../scripts/smoke/lab.py) writes one [approved endpoint recipe](recipes.md) in its temporary directory after creating the managed pool. It checks that a stale digest is refused and that the stored recipe matches the reviewed settings. The processes and data directory are removed on exit. Stop the separately launched simulator when finished.

### Existing private lab

1. In the repository root, activate the application's Python environment. For a new lab, install with `python -m pip install -e .` and configure the database, Redis, encryption keys and local administrator. Run `inferiallm init` once, or `inferiallm migrate` on an existing lab database. Set `HOST=127.0.0.1` before running the server. Obtain the current organization ID from the dashboard or by running the helper without `--attach` against a running local server.

```sh
python scripts/smoke/simulator.py --email admin@example.com
```

2. Stop the app. Install the plugin, copy its example to a private path, and replace the organization placeholder. Keep the resource ID `rack-1`. Add the exact loopback host to the upstream allowlist only for this isolated fixture.

```sh
python -m pip install ./plugins/managed-endpoints
export INFERIA_ENDPOINTS_FILE="$HOME/inferia-lab-endpoints.yaml"
cp -n plugins/managed-endpoints/example.yaml "$INFERIA_ENDPOINTS_FILE"
export INFERIA_DEPLOYMENT_RECIPES_FILE="$HOME/inferia-lab-recipes.json"
cp -n deploy/recipes/approved.json "$INFERIA_DEPLOYMENT_RECIPES_FILE"
# Edit the organization field before starting the server.
export INFERIA_COMPUTE_PROVIDERS=worker,managed
export UPSTREAM_ALLOWED_INTERNAL_HOSTS=127.0.0.1
export HOST=127.0.0.1
inferiallm providers enabled
inferiallm start
```

3. In a second shell, confirm `curl --fail http://127.0.0.1:8000/readyz` succeeds. Create a `managed` pool named `lab-model` with resource ID `rack-1`. Use **Copy pool ID** under **New deployment → Deploy a recipe** or capture the UUID from the [operator API](../../src/orchestration/API.md#deploy-and-verify).
4. Add this entry to the `recipes` array in the private `inferia-lab-recipes.json` file. Replace the pool UUID. This approval belongs only to the simulator.

```json
{
  "id": "echo", "name": "Echo · routing test", "model": "lab-model",
  "revision": "sim-1", "provider": "managed", "source": "endpoint",
  "engine": "vllm", "pool_id": "<pool_uuid>", "gpu_per_replica": 1
}
```

5. Reload **New deployment**. Choose the pool and the **Echo · routing test** recipe. Set the deployment name to `lab-model` and select **Deploy**. Wait for **Running**, then create a key scoped to that deployment. Store the returned secret in a private file outside the repository, such as `$HOME/.inferia-lab-key`. Run the probe in the application's Python environment. Supply `--port` for a nondefault app port.

```sh
INFERIA_API_KEY="$(cat "$HOME/.inferia-lab-key")" python scripts/smoke/inference_load.py --phases 10x5
```

The standalone `simulator.py --attach` command is for legacy labs without a recipe file. It uses raw pool deployment. Keep recipe enforcement enabled on configured sites and use the steps above.

Use the disposable lab for larger tests. Each phase is requests per second × seconds. The probe schedules arrivals independently of response speed. It measures from scheduled arrival to the first nonempty text token and the last frame. It checks the complete echoed text and `[DONE]`. A missing response, client capacity limit, stream error or missed p99 threshold returns a nonzero exit code. Use `--model` if the deployment name differs. Revoke the key, remove the test deployment and pool, then remove the lab recipe, endpoint entry and test-only loopback permission.

## Test the gateway under load

With the simulator running and the preview dependencies installed, use a five-second warmup, one minute at 100 requests per second and a five-second recovery.

```sh
uv run --no-sync python -u -m scripts.smoke.lab --check-preview \
  --phases 20x5,100x60,20x5 --p99-ms 1000
```

Expect 6,200 scheduled requests. Review every phase. A missed send counts as a failure even if all submitted streams complete. Compare scheduled, attempted and successful requests, first text and completion time. Check the recovery phase and the final usage reconciliation. A busy load generator can miss sends. Use a separate client host for a site test.

Save results with the tested build, model, host configuration and request mix. Short echo responses exercise the gateway. Measure the real model separately before quoting capacity.

## Measure the daily usage writer independently

The [writer regression test](../../src/tests/api_gateway/test_local_accounting.py) checks that repeated usage for one key, date and model totals correctly and that other keys, dates and models stay separate.

To repeat it, use the [test database setup](../../CONTRIBUTING.md#run-database-tests) and run

```sh
INFERIA_TEST_USAGE_EVENTS=1000000 python -m pytest -q -s \
  src/tests/api_gateway/test_local_accounting.py::test_usage_batch_roundtrip
```

The test uses one connection and a temporary PostgreSQL table. It omits the gateway, authentication, GPU serving, Redis, log storage and credit ledger. Temporary tables also avoid the durability costs of production tables. Measure customer traffic through the gateway separately.

## Before promising capacity

Use [independent load generators](load-testing.md) and [estimate the required replicas](capacity.md). Repeat with a representative distribution of prompt sizes, long generations, many keys and concurrent tenants. Compare a direct engine baseline to the gateway. Measure p95 and p99 first text, inter-token delay, successful output tokens per second, cost per million tokens, failures, queue drain time and fairness. Test model reload, gateway loss, slow storage, exhausted capacity and node replacement. Reconcile the ledger and usage counters after every phase. See [operating limits](platform.md) and [cluster verification](kubernetes.md#4-verify-before-admitting-traffic).
