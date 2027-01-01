# Routing inference traffic

Applications call `POST /inf/v1/chat/completions` on the unified server with an Inferia API key and the deployment name in `model`. The Anthropic-compatible `POST /inf/v1/messages` surface goes through the same chat pipeline. Operators choose one path for each workload.

| Workload | How to configure it | Who selects the serving replica |
| --- | --- | --- |
| One worker | Leave `ENVOY_URL` unset and keep `INFERIA_WORKER_ROUTING=default` | The deployment's worker endpoint |
| Existing Envoy group | Set `ENVOY_URL=http://front-envoy:10000` | Envoy round-robins over the existing pool, engine and model group |
| Replicated vLLM workers | Set `INFERIA_WORKER_ROUTING=prefix` on the API, inference and orchestration services | Inferia selects an authorized worker, optionally through an exact Envoy cluster |
| Operator-managed OpenAI-compatible router | Register an external `openai` deployment with the router's HTTPS base URL, upstream model ID and API key. Leave `EXTERNAL_PROXY_URL` empty | The external router, for example [llm-d](https://llm-d.ai/) or [AIBrix](https://github.com/vllm-project/aibrix) |
| Shared external proxy | Set `EXTERNAL_PROXY_URL` to an OpenAI-compatible base URL, optionally ending with `/v1` | The configured proxy receives requests for all external provider engines in OpenAI format |

A shared proxy receives upstream provider credentials. Use a trusted endpoint. Private upstream addresses require exact trusted hosts in `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. Keep the Envoy listener, worker ports, control-plane endpoints and metrics on trusted networks. The supplied Envoy worker clusters use HTTP. With prefix routing enabled, a worker advertising HTTPS can be used directly, but is excluded from that plaintext Envoy path.

## Enable prefix affinity

1. Apply `inferiallm migrate` before starting the updated services. Migration `20261231_worker_replica_parent.sql` adds the autoscaler's indexed parent link. Existing children created before this migration must be independently verified and drained or recreated. User-controlled configuration cannot establish group membership. Encrypted configuration no longer interferes with finding new children for scale-in.
2. Use a worker pool with an inference token and a vLLM engine that accepts [cache salts](https://docs.vllm.ai/en/stable/design/prefix_caching/) and has automatic prefix caching enabled. Keep tenant trust boundaries at the deployment level. Other engines, non-worker targets, and externally managed caches have their own isolation requirements.
3. Apply these settings consistently, then restart the services. In unified mode there is one environment.

```dotenv
INFERIA_WORKER_ROUTING=prefix
INFERIA_PREFIX_CHARS=512
INFERIA_PREFIX_LOAD_SKEW=1
CONTEXT_CACHE_TTL=5
```

The control plane returns up to 256 ready worker targets for the authorized deployment and linked children. The query requires the same organization, pool, engine, model type and upstream model. It excludes terminating nodes, heartbeats older than five minutes, health scores under 50 and deployments outside `RUNNING`. A nonempty snapshot can remain cached for `CONTEXT_CACHE_TTL` seconds (default 30). With Envoy, allow time for its CDS refresh and health checks too. The model catalog reports the managed deployment's state, while request admission checks current replica eligibility.

The gateway reads up to eight initial text messages and 512 characters by default (configurable from 128 to 4096). It derives an organization- and deployment-specific salt from the pool credential, overwrites the upstream `cache_salt` and uses rendezvous hashing over the prefix and worker identity. Prefixes shorter than 128 characters use a least-busy target. When the preferred replica has more active requests than the least-busy replica plus `INFERIA_PREFIX_LOAD_SKEW`, the least-busy group takes the request. Set skew to zero for stricter load balancing. The router keeps up to 4,096 worker load and breaker records per process. It stores no prompts. Request payload logging is a separate policy.

Hosted chat on vLLM uses a different [cache salt](https://docs.vllm.ai/en/latest/usage/security/) for each customer or distributor account. Worker prefix routing also separates these accounts when selecting a replica. Serving key rotation starts a fresh cache scope. Test salt support before enabling shared hosted access. Other engines, media routes and external caches need their own tenant isolation.

This predicts reuse. Only engine telemetry can confirm cached KV blocks. Load and circuit breakers are local to each gateway process. For distributed KV event tracking or disaggregated prefill and decode, use a dedicated scheduler behind the external endpoint. See the [Kubernetes guide](kubernetes.md).

The worker receives its own deployment ID. Logs, quotas and admission limits stay on the requested parent. A transport error or upstream 5xx opens that worker's circuit for ten seconds. Subsequent requests can use other eligible targets. No healthy target returns HTTP 503. The gateway never replays a partial stream. The supplied [Envoy retry policy](../../envoy/envoy.yaml) allows one retry on connection failure or a refused stream, following [Envoy's retry definitions](https://www.envoyproxy.io/docs/envoy/latest/configuration/http/http_filters/router_filter). Setting `INFERIA_WORKER_ROUTING=default` and restarting restores the previous routing policy.

## Bound concurrency and monitor overload

Settings apply per process. Size the sum of all gateway limits against measured backend capacity.

| Setting | Default | Behavior |
| --- | ---: | --- |
| `UPSTREAM_PER_DEPLOYMENT_MAX_IN_FLIGHT` | 100 | Active requests per logical deployment, including streams through their final token. Zero disables this limit |
| `UPSTREAM_GLOBAL_MAX_IN_FLIGHT` | 0 | Optional process-wide active limit. Zero disables it |
| `UPSTREAM_PER_DEPLOYMENT_MAX_QUEUED` | 128 | Waiters per deployment. Zero rejects immediately when busy |
| `UPSTREAM_MAX_QUEUED` | 1024 | Total waiters. Zero rejects immediately when busy |
| `UPSTREAM_SLOT_ACQUIRE_TIMEOUT_SECONDS` | 20 | One combined waiting budget for deployment and global capacity |
| `API_KEY_VERIFY_CONCURRENCY` | 4 | Concurrent bcrypt verifications per API process. Up to eight times this many distinct checks may be outstanding |

A busy deployment waits for its own slot before acquiring global capacity. Active and queued users retain their semaphore even if it expires in the idle cache. Full queues and expired waits produce 429. A stream whose HTTP headers have already been sent reports an SSE error frame instead. The [hosted chat backup](rollouts.md#set-a-backup-for-chat) waits for the first frame to distinguish a local refusal from an interrupted stream. Always check the final stream status. Concurrent identical key checks share one bcrypt operation and recheck active database records on each verification. Excess verification demand returns 503.

Scrape `/inf/metrics` privately. Inspect `inferia_worker_routes_total` by `reason` (prefix, least_busy, spillover, unavailable), `inferia_upstream_queued_requests`, `inferia_upstream_in_flight_requests`, and the streaming TTFT histogram. For example, this query reports the p95 time to first token per deployment, in seconds.

```promql
histogram_quantile(0.95,
  sum by (deployment, le) (rate(inferia_inference_ttft_seconds_bucket[5m])))
```

Before rollout, repeat a long shared prefix against two workers, vary the suffix, hold one stream open, then drain a worker. Confirm affinity, spillover, cancellation cleanup and recovery with the gateway counters and vLLM cache metrics. Repeat with a different organization and verify the tenant boundary. Compare p95 and p99 latency against the default policy under representative traffic before enabling it broadly.
