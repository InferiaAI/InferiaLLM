# How the gateway chooses a model server

An app sends an Inferia key and a deployment name to `POST /inf/v1/chat/completions`. The gateway checks access and usage limits, substitutes the model ID the server expects, forwards the request and records usage. `POST /inf/v1/messages` follows the same chat path. [Customers and distributors](distribution.md#customer-access) use hosted keys and published model names under `/api/hosted/v1`.

Suppose every support request starts with the same long manual. A model server can keep the calculations for that opening in memory. This is the **key-value (KV) cache**. Sending the next request to the same server can shorten the wait for the first token. If that server is busy, another copy may answer sooner.

## Choose a route

| Where the model runs | Starting behavior | When to change it |
| --- | --- | --- |
| [Dedicated servers](../../apps/worker/README.md) | The gateway calls the assigned worker directly. The worker's vLLM GPU defaults enable prefix caching. | With several copies of a chat model, try [worker prefix affinity](#enable-prefix-affinity) for repeated text. |
| [Kubernetes fleet](fleet.md) | The gateway calls a Kubernetes Service. Kubernetes distributes connections. The [sample recipe](../../deploy/k8s/fleet/recipe.json) enables prefix caching on each copy. | To choose a pod based on reported cache contents, [connect an llm-d router](#choose-a-kubernetes-cache-option). |
| [Existing endpoint](#connect-a-router-or-existing-endpoint) | The gateway calls the registered URL. The service behind that URL chooses the server. | Use this for an independently managed model or an OpenAI-compatible router. |

The [autoscaler](kubernetes.md#3-turn-on-queue-aware-autoscaling) adjusts the number of copies independently of how requests reach them.

## Enable prefix affinity

This setting applies to worker-hosted vLLM chat with a pool inference token. It predicts reuse from the beginning of the text. The worker router cannot see the contents of GPU memory.

1. Run `inferiallm migrate` during upgrades. For copies created before `20261231_worker_replica_parent.sql`, verify their parent links. Drain or recreate any without a trusted link.
2. Start two eligible copies. Verify that vLLM accepts [cache salts](https://docs.vllm.ai/en/stable/design/prefix_caching/) and prefix caching is enabled. Check the [worker settings](../../apps/worker/README.md) for overrides.
3. Set these values on the API, inference and orchestration services and restart them. Unified installations share one environment.

```dotenv
INFERIA_WORKER_ROUTING=prefix
INFERIA_PREFIX_CHARS=512
INFERIA_PREFIX_LOAD_SKEW=1
CONTEXT_CACHE_TTL=5
```

With these settings, the gateway compares up to 512 characters from the first eight text messages. Fewer than 128 usable characters go to a least-busy worker. Matching longer openings favor the same worker. If that worker has two active requests and another has none, the idle worker gets the next request.

<details>
<summary>Worker selection, failures and rollback</summary>

`INFERIA_PREFIX_CHARS` accepts 128 to 4,096 characters. Reduce `INFERIA_PREFIX_LOAD_SKEW` to zero to favor the least-busy workers whenever loads differ.

The control plane lists up to 256 ready targets from the running deployment and linked copies with matching organization, pool, engine, model type and upstream model. It excludes terminating nodes, heartbeats at least five minutes old and health scores below 50.

The gateway caches nonempty lists for up to `CONTEXT_CACHE_TTL` seconds. The installer sets 60 seconds and the application uses 30 if unset. Shorter lifetimes refresh the list faster at the cost of more lookups. Each gateway process tracks load and failures for up to 4,096 workers independently.

A failed connection or upstream 5xx takes the worker out of consideration for ten seconds. If no healthy target remains, the gateway returns 503. The selected worker receives its own deployment ID. Logs, quotas and admission limits stay with the requested parent. To roll back, restore `INFERIA_WORKER_ROUTING=default` and the previous cache lifetime, then restart the services.

**Optional Envoy proxy.** The [Compose instructions](containers.md#optional-services) enable Envoy for worker traffic. In default mode it rotates through a pool, engine and model group. With prefix affinity, Inferia selects the exact worker and Envoy forwards to it. Allow time for discovery and health checks. The supplied configuration uses HTTP to workers and excludes HTTPS workers from prefix routing through Envoy. Leave `ENVOY_URL` unset for direct connections. Keep the proxy and worker ports private.

</details>

## Choose a Kubernetes cache option

The [fleet profile](../../deploy/k8s/fleet/profile.yaml) leaves both options off. Choose at most one per vLLM chat profile. The [validator](../../src/providers/k8s/profile.py) rejects configurations that combine them.

| Need | What the operator configures | What to check |
| --- | --- | --- |
| Keep more cached work on the same server | [LMCache](kubernetes.md#optional-cache-and-routing-integrations) requires a compatible image pinned by digest and a positive `lmcache_cpu_gb` per GPU. Inferia adds that memory to the pod budget. | Verify the connector starts and repeated prompts improve first-token time within the memory budget. This cache lives in the pod's CPU memory. It is local to that pod. |
| Choose a pod using reported KV cache blocks | [llm-d cache events](kubernetes.md#publish-cache-events-for-an-llm-d-router) require a separately installed router, tokenizer and Gateway. Isolate the event port first. Set `llm_d_kv_events: true` and deploy new pods. | Check the router receives events from every replica. Route through the [InferencePool](../../deploy/k8s/inference-pool.yaml) and register the router as a separate deployment below. The original Service still bypasses the router. |

Test new deployments privately before moving traffic. Event streams can reveal prompt token IDs. Limit TCP 5556 to the trusted subscriber. After a router restart, earlier entries can be missing until the engines publish them again. Keep the previous route available for rollback.

## Connect a router or existing endpoint

Use an authenticated HTTPS base URL for a separately operated service such as [llm-d](https://llm-d.ai/) or an OpenAI-compatible [AIBrix](https://aibrix.readthedocs.io/) endpoint.

1. Leave `EXTERNAL_PROXY_URL` unset for direct access. For private addresses, add only the exact trusted hostname to `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. Ensure network policy allows the gateway to reach it.
2. Open **Deployments → New deployment → Connect endpoint**. Choose **Chat and vision**. Enter the base URL, for example `https://router.example.com/v1`, the exact served **Model ID** and its upstream API key. Give the route a distinct name such as `support-chat-routed` and select **Register endpoint**.
3. Send a [private test request](site.md) using the new name and a scoped Inferia key. Confirm it appears at the router and reaches the intended model. Test the original route separately before switching applications or hosted offers.

If you set `EXTERNAL_PROXY_URL`, the shared proxy receives external provider requests in OpenAI format and their upstream credentials. Use only a trusted service.

## Verify routing and cache isolation

- Send the same long opening with varied questions, then unrelated requests of comparable length. Compare first-token latency, cache hits and queue depth against the original route. Hold several streams open on the preferred worker and check that new traffic shifts. Drain one worker and repeat.
- On the private `/inf/metrics` endpoint, `inferia_worker_routes_total` counts worker decisions by reason (`prefix`, `least_busy`, `spillover`, `unavailable`). A prefix decision alone cannot prove reuse. Check the engine's prefix hits and queries. With the [Kubernetes monitoring rules](../../deploy/k8s/monitoring.yaml), use `inferia_model:prefix_cache_hit_ratio:rate5m` and `inferia_model:kv_cache_usage_ratio:max`.
- Worker affinity replaces a caller's cache salt with one scoped to the organization and deployment. Hosted vLLM chat further separates customers and distributors by account. Rotating the hosted serving key changes that scope. Verify isolation with two accounts. For external routers and other engines, establish isolation at the serving service before sharing capacity. The routing algorithm retains no prompt text. [Request logging](security.md) is configured separately.

This query shows the time in seconds within which 95% of measured successful streams reached their first token over five minutes. Count failed and interrupted streams separately.

```promql
histogram_quantile(0.95,
  sum by (deployment, le) (rate(inferia_inference_ttft_seconds_bucket[5m])))
```

## Bound concurrency and monitor overload

Limits apply per process. Compare the total across gateway replicas with [measured capacity](load-testing.md). The [fleet example](../../deploy/k8s/fleet/kustomization.yaml) allows 64 active requests per deployment and 80 overall per web process. It inherits smaller queues and a two-second wait limit from the [control plane](../../deploy/k8s/control-plane/kustomization.yaml).

| Setting | Application default | Behavior |
| --- | ---: | --- |
| `UPSTREAM_PER_DEPLOYMENT_MAX_IN_FLIGHT` | 100 | Active requests per logical deployment, including streams through completion. Zero disables this limit |
| `UPSTREAM_GLOBAL_MAX_IN_FLIGHT` | 0 | Active requests across deployments. Zero disables this limit |
| `UPSTREAM_PER_DEPLOYMENT_MAX_QUEUED` | 128 | Waiting requests per deployment. Zero rejects immediately when busy |
| `UPSTREAM_MAX_QUEUED` | 1024 | Total waiting requests. Zero rejects immediately when busy |
| `UPSTREAM_SLOT_ACQUIRE_TIMEOUT_SECONDS` | 20 | Combined wait for deployment and global capacity |
| `API_KEY_VERIFY_CONCURRENCY` | 4 | Concurrent key verifications per API process. Up to eight times this many distinct checks may be outstanding |

Watch `inferia_upstream_queued_requests` and `inferia_upstream_in_flight_requests`. A request waits for a deployment slot before taking global capacity. Full queues and expired waits produce 429. Excess key verification demand returns 503.

After streaming starts, an error can arrive inside an HTTP 200 response. Check the final stream status. The gateway never replays a partial stream. The [hosted chat backup](rollouts.md#set-a-backup-for-chat) waits for the first frame to distinguish a refusal from an interrupted stream. The supplied [Envoy policy](../../envoy/envoy.yaml) allows one retry for connection failure or a refused stream.
