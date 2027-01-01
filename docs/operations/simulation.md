# GPU-free serving lab

Use this lab to check model registration, access, streaming, usage and recovery before scheduling GPU time. [llm-d-inference-sim](https://github.com/llm-d/llm-d-inference-sim) stands in for the engine. It echoes a unique message with configurable timing. A successful run proves that the tested requests reached the service and returned the right text. It cannot measure model quality, GPU throughput or cache hits.

## Run it on a private development machine

Start the simulator first, then choose the disposable lab or an existing private installation. They use loopback deliberately. A container's own loopback interface does not reach the host. For a containerized app use a trusted HTTPS service origin reachable from inside the app.

Start the simulator in one terminal.

```sh
docker run --rm -p 127.0.0.1:58180:58180 ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617 \
  --model lab-model --port 58180 --mode echo --max-num-seqs 128 \
  --time-to-first-token 20ms --inter-token-latency 5ms
```

The measured run used a Go build from [commit ca42870](https://github.com/llm-d/llm-d-inference-sim/tree/ca42870cfe0e0098335f6c809f4dec2f8bce1380) with the HTTP listener restricted to loopback and the same arguments. The container command is an alternative. Confirm `curl --fail http://127.0.0.1:58180/v1/models` lists `lab-model`.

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

This uses the real control channel, registration, heartbeat and removal. A local test server answers the Docker startup calls. No model container runs on a GPU.

1. Open the private `sign-in.txt` file in the printed temporary directory. It contains disposable accounts and keys. Keep it out of screenshots and logs. Use the operator credentials at [the dashboard](http://127.0.0.1:8000/dashboard). Run the command in that file to get the current six-digit verification code.
2. Open **Deployments → New deployment → Deploy a recipe** and select the lab pool. Review the `echo` recipe for `lab-model`. The lab already deployed it. Return to **Overview → Try model**. Send a short message to `lab-model`. The reply should repeat it. Refresh **Overview** and verify the request count increased.
3. Open [the customer portal](http://127.0.0.1:8000/api/hosted/) and sign in with the temporary customer account to see its balance and first request. New signups start with zero credit. The two funded lab accounts use simulated funds.
4. Optionally run `node scripts/smoke/portal.mjs /path/to/sign-in.txt` while the preview is active. This requires Chrome and the Playwright Node package available locally or via `NODE_PATH`. It signs up a new customer, replaces the key, checks mobile and desktop layouts and reconciles a simulated paid request against the funded account.
5. Stop the lab with Ctrl+C. This removes the temporary installation, including its database, credentials and local authenticator. Stop the simulator separately. Never expose this installation or reuse its test keys.

### Disposable lab

Use Python 3.12 and uv 0.13.8. Put the PostgreSQL server tools (`initdb` and `postgres`) and `redis-server` on your PATH. Run as an unprivileged user in a clean checkout. The measured setup used PostgreSQL 17. In another terminal, from the repository root, run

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

## Current gateway result

Two local 0.2.0 development runs used the [llm-d v1.1.0 source](https://github.com/llm-d/llm-d-inference-sim/tree/c94a55a24e1508040f6821ac0d3cd315f1a99b93) with its listener bound to loopback. The simulator, PostgreSQL 17, Redis, gateway and client shared one Mac. Each run used the disposable lab schedule above. The sequence was 20 requests/s for five seconds, 50 for one minute, 100 for two minutes and 50 for 30 seconds.

| Run | Scheduled | Completed | First text p99 at 100/s | End-to-end p99 at 100/s |
| --- | ---: | ---: | ---: | ---: |
| Initial | 16,600 | 16,275 | 4,440.06 ms | 4,521.98 ms |
| Separate process group | 16,600 | 16,600 | 58.50 ms | 107.26 ms |

The initial run missed 35 sends and reported 290 transport failures. The cause was not isolated. Counts for successful requests matched across logs, daily usage and Redis in both runs. The repeat counted 415,000 tokens. A separate 150-request check passed the native worker handshake against a Docker stub, customer and distributor accounting, controller outage and restore checks.

Use a separate client host and real models for a capacity decision. These short echo responses cannot predict GPU throughput or an uptime guarantee.

### Earlier package checks

Using the installed wheels, run `python -u -m scripts.smoke.lab --preview --phases 20x5,100x60,20x5 --p99-ms 1000` to repeat the distribution build check. The load phase exercises the private gateway. The lab tests customer and distributor calls separately.

| Package run | Scheduled | Completed | First text p99 at 100/s | End-to-end p99 at 100/s |
| --- | ---: | ---: | ---: | ---: |
| [Recipe controls](results/recipes.jsonl) | 6,200 | 6,200 | 49.79 ms | 98.18 ms |
| [Distribution, missed send](results/distribution-missed-slot.jsonl) | 6,200 | 6,199 | 52.74 ms | 102.78 ms |
| [Distribution, repeat](results/distribution.jsonl) | 6,200 | 6,200 | 50.56 ms | 98.05 ms |
| [0.2.0b1, missed sends](results/beta-missed-slots.jsonl) | 6,200 | 6,195 | 61.63 ms | 108.93 ms |
| [0.2.0b1, repeat](results/beta-repeat.jsonl) | 6,200 | 6,200 | 56.19 ms | 103.42 ms |

The generator missed one scheduled send during the distribution test and five during the first beta test. All submitted streams completed. Logs, daily usage and Redis agreed on 6,199 requests and 154,975 tokens for the first miss and 6,195 requests and 154,875 tokens for the second. Both repeats used the original schedule and threshold. Each store recorded 6,200 requests and 155,000 tokens on each repeat.

The beta tests used the wheels built from `ae635e60` and `--check-preview` to stop after the recovery checks. During the first run, the generator fell 23.64 ms behind a 10 ms request interval. Run the load generator on a separate host before making capacity commitments.

### Batched writer baseline

The [batched writer run](results/batched.jsonl) used the locked core, managed endpoint plugin and batched writers. The simulator, one web process, one controller, PostgreSQL 17, Redis and one load generator shared a macOS arm64 host. The probe sent small unique prompts with a maximum of 32 output tokens and checked the full echoed text. It scheduled 8,100 streams with no missing arrivals or failed responses. PostgreSQL logs, daily usage and Redis each recorded 8,100 requests and 202,500 tokens.

| Phase | Offered requests/s | Duration | Successful streams | First text p50 / p95 / p99 | End-to-end p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Warmup | 20 | 5 s | 100 / 100 | 23.58 / 44.10 / 228.61 ms | 275.46 ms |
| Steady | 50 | 30 s | 1,500 / 1,500 | 23.01 / 24.10 / 28.42 ms | 74.50 ms |
| Burst | 100 | 60 s | 6,000 / 6,000 | 22.46 / 24.93 / 53.06 ms | 102.78 ms |
| Recovery | 50 | 10 s | 500 / 500 | 23.33 / 25.12 / 28.80 ms | 75.26 ms |

To repeat this exact schedule, use `uv run --no-sync python -u -m scripts.smoke.lab --phases 20x5,50x30,100x60,50x10 --p99-ms 500` after setting up the disposable lab. The [scheduled smoke workflow](../../.github/workflows/simulation.yml) uses a shorter schedule on a shared runner. It checks connectivity and arithmetic. Use dedicated infrastructure for performance measurements.

## Measure the daily usage writer independently

The [writer regression test](../../src/tests/api_gateway/test_local_accounting.py) submitted **1,000,000 synthetic events for the same key, date and model** on this host. At 64 events per batch the writer issued 15,625 transactions in 23.905 seconds. PostgreSQL returned exactly one million requests, three billion input tokens and one billion output tokens. The test also verified that different dates, keys and models produce separate rows.

To repeat it, use the [test database setup](../../CONTRIBUTING.md#run-database-tests) and run

```sh
INFERIA_TEST_USAGE_EVENTS=1000000 python -m pytest -q -s \
  src/tests/api_gateway/test_local_accounting.py::test_usage_batch_roundtrip
```

The test uses one connection and a temporary PostgreSQL table. It omits the gateway, authentication, GPU serving, Redis, log storage and credit ledger. Temporary tables also avoid the durability costs of production tables. Use this number to check grouping and arithmetic. It cannot predict the throughput of the installation.

## Earlier gateway measurements

The following runs preceded the batched writer and updated load driver. They show the effect of sharing local resources. The current probe also counts missed scheduling slots as failures and limits memory used for timing samples.

With the updated Python lock and an [isolated process group](results/locked-isolated.jsonl), the gateway completed 16,600 of 16,600 streams including warmup. Usage matched across three stores at 415,000 tokens. At 100 requests/s for two minutes the p99 first text was 42.80 ms. When [the backend regression suite ran on the same machine](results/locked-shared-host.jsonl), the equivalent burst lost 24 of 12,000 connections. The p99 scheduling delay on the client alone was 2,177 ms. The next 1,500 streams completed. These runs used different disposable databases and the same simulator.

### Initial baseline

One macOS arm64 host ran the load generator, Python 3.12 unified app, PostgreSQL 17, Redis and simulator. The test used one deployment, one private key, short unique prompts, a maximum of 32 output tokens and up to 256 outstanding requests. The simulator used 128 sequence slots, a target first-token delay of 20 ms and 5 ms between tokens. The 500 ms p99 limit was a lab check.

| Phase | Offered requests/s | Duration | Successful streams | First text p50 / p95 / p99 | End-to-end p99 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Steady | 50 | 60 s | 3,000 / 3,000 | 22.75 / 24.36 / 33.13 ms | 81.09 ms |
| Burst | 100 | 120 s | 12,000 / 12,000 | 22.13 / 23.99 / 46.65 ms | 91.73 ms |
| Recovery | 50 | 30 s | 1,500 / 1,500 | 22.79 / 24.12 / 30.31 ms | 75.99 ms |

[Raw phase results](results/single-server.jsonl). The busiest phase completed 99.95 requests/s with 30 outstanding at peak. Across all three phases the increments in PostgreSQL request logs, daily usage and Redis counters agreed at **16,500 requests and 412,500 tokens**. These are core usage counters. The hosted ledger was checked separately with engine-reported counts.

### Failure evidence

- With five simulator slots a preliminary run flattened near 76 requests/s. A 150 requests/s four-second burst returned 72 stream errors in 600 attempts. The next 75 requests succeeded. The simulator's own concurrency setting materially changes the result.
- With 128 slots and multiple test processes sharing PostgreSQL, [a ten-minute phase](results/shared-postgres.jsonl) completed all 30,000 requests. Its p99 first text rose to 1,053 ms. The next 6,000-request burst lost 58 client connections. All 1,000 recovery requests succeeded. Redis usage undercounted by 3,017 requests.
- [A second shared run](results/shared-postgres-retry.jsonl) used HTTP connection reuse and a bounded wait for Redis. It lost 147 of 15,000 requests. Redis counted all 14,853 completions. PostgreSQL reported connection exhaustion and recorded 14,521 usage increments and 14,291 request logs. Database exhaustion explains the missing writes. The client connection errors were not isolated to a single cause.
- The passing run above used one installation with a smaller bounded database pool. Both topology and configuration changed. The ten-minute phase and multi-instance failure case still need to be repeated on dedicated infrastructure before setting a capacity claim.

### Commercial and worker checks

Customer and distributor credentials both reached the simulator through the hosted API. Each account received a single credit after an identical grant was submitted twice. Two responses per account, one streamed, cost 18 microdollars in total and left no hold. Repeated request IDs returned 409. An empty balance returned 402. Rotating the customer key invalidated the old key. The worker protocol exercise registered a simulated host after submitting a deployment, received a load command over WebSocket, acknowledged it and observed `RUNNING`. The second host hit the one-node limit. This exercise did not launch a GPU container.

## Before promising capacity

Use [independent load generators](load-testing.md) and [estimate the required replicas](capacity.md). Repeat with a representative distribution of prompt sizes, long generations, many keys and concurrent tenants. Compare a direct engine baseline to the gateway. Measure p95 and p99 first text, inter-token delay, successful output tokens per second, cost per million tokens, failures, queue drain time and fairness. Test model reload, gateway loss, slow storage, exhausted capacity and node replacement. Reconcile the ledger and usage counters after every phase. See [operating limits](platform.md) and [cluster verification](kubernetes.md#4-verify-before-admitting-traffic).
