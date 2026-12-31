# How a deployment works

## Control and traffic

An operator installs only the integrations needed at a site. The [provider catalog](../../src/orchestration/provisioning/engine/catalog.py) resolves installed packages and site names at startup. The dashboard uses this list. The API checks permission and forwards the authenticated organization to orchestration. Each pool stores the owner, available resource types, location, optional node cap and provider-specific settings.

```mermaid
sequenceDiagram
    participant Operator
    participant API as Operator API
    participant Control as Orchestration
    participant DB as PostgreSQL
    participant Engine as Worker or Kubernetes
    participant Client
    participant Gateway
    Operator->>API: Select pool, model, GPU count and targets
    API->>Control: Authorized organization and deployment
    Control->>DB: Reserve capacity and record placement
    Control->>Engine: Load or provision model
    Engine-->>Control: Readiness and endpoint
    Control->>DB: Record RUNNING
    Operator->>API: Issue a deployment key
    Client->>Gateway: Request a model with its key
    Gateway->>API: Resolve access and policy on cache miss
    Gateway->>Engine: Forward after admission
    Engine-->>Gateway: Tokens and final usage
    Gateway-->>Client: Stream tokens
    Gateway->>DB: Record request and aggregate usage
```

The [placer](../../src/orchestration/models/model_deployment/pool_placer.py) prefers a ready host with the smallest sufficient free allocation. Busy rows can be skipped so independent work proceeds. If no host fits, the transaction locks the pool, checks again, then checks the node cap before starting another node. A direct service has its own deployment binding and cannot receive a second worker load command. The node cap limits new registered hosts and cold-start placements. Use a separate namespace GPU quota for the replicas inside a Kubernetes service.

The unified app calls local usage and log handlers directly. Split services use the internal API. Redis holds short-lived counters, and PostgreSQL stores durable usage and deployments. The optional [hosted ledger](distribution.md) reserves credit before forwarding and settles from engine usage. Core activity logs and estimates are operational data. Do not invoice from them.

## Choose one owner for scaling and routing

| Situation | Capacity owner | Where a request goes |
| --- | --- | --- |
| Dedicated Linux servers | Site administrator registers workers | Gateway selects the deployment's worker. Optional [prefix routing](gateway-routing.md) favors eligible replicas that may have cached similar input |
| Dedicated GPU cluster | Kubernetes places pods. KEDA varies replica count. Cluster operator adds machines | Default cluster Service or the site's configured inference router |
| Existing GPU cloud service | Upstream operator manages engines and replicas | Managed endpoint or authenticated external deployment |

Use [llm-d](https://github.com/llm-d/llm-d) for a cluster that already operates a compatible gateway and needs engine-aware routing. The [cluster guide](kubernetes.md#optional-cache-and-routing-integrations) shows the selector and gateway boundary. An [AIBrix](https://github.com/vllm-project/aibrix) or [NVIDIA Dynamo](https://github.com/ai-dynamo/dynamo) installation can also be evaluated behind a compatible service. Validate model discovery, stream termination, usage, authorization, cancellation and failure handling at that boundary. Only the llm-d simulator was run in this lab. Running several independent schedulers against one workload makes scaling decisions harder to verify.

## Set capacity and service targets

1. Record the model revision, engine image digest, hardware, parallelism, context limit, input and output length distribution, concurrency and expected prefix reuse. Use the [cluster profile](../../deploy/k8s/vllm-profile.yaml) to constrain hardware and the [namespace quota](../../deploy/k8s/gpu-quota.yaml) to cap total GPUs.
2. Define the customer-visible measurement before testing. For example, require 99.9% successful admitted requests over 30 days, p95 time to first text below two seconds and p95 inter-token time below 50 ms. These are example objectives. Record quota denials, overload, timeouts and disconnects separately. Include overload in the availability calculation for customers within their agreed limits.
3. Measure a single replica first. Increase concurrency until throughput flattens or latency exceeds an objective. Repeat for cold prompts and repeated prefixes. Set the in-flight target below the measured knee. Compare tensor parallelism and cache offload one change at a time. A model that fits on one GPU may benefit more from independent replicas.
4. Set per-deployment and total in-flight limits on each gateway. Divide the measured backend budget across gateway processes. Limit waiting time to what the client can tolerate. Alert on rejected admissions, queue depth, missing metrics, slow first token, interrupted streams, stale workers and unsettled credit holds.
5. Test replica loss and a burst while replacements start. Include registry and storage bandwidth, cold model load time and the cost of spare warm replicas. Only then set a contractual SLA with a written measurement window, exclusions, incident process and remedies.

## Read the dashboard

In **Overview**, choose a model and a time range. Compare request counts with the 95th percentile of the wait for the first token in each interval. Hover or use the arrow keys to inspect matching intervals. A gap means no measured first token. The success target counts logged requests with status below 400. The time target counts individual streams with a recorded first token. A target can look healthy on very few samples, so check the count.

**Usage** separates three measurements. The first is the average wait at the gateway for a first token. Output speed estimates the average rate after that token. For each successful stream with at least two output tokens, the gateway divides the remaining token count by the positive time left until the stream closes. Total duration includes both the initial wait and the rest of the response. Non-streaming requests have a duration but no first-token measurement. **Sandbox** measures the first visible answer in the browser, which can include network delay.

Overview uses the reporting database and returns up to 60 intervals and 500 active model names. Use a separate reporting replica for larger installations. For continuous alerting, use the [gateway and engine metrics](kubernetes.md) and independent client probes. A dashboard snapshot alone cannot establish compliance with a customer agreement.

## Detect missing Kubernetes replicas

A deployment can serve requests from one replica while KEDA asks for three. Check the live StatefulSet and scheduler events after scaling. The dashboard deployment state alone cannot show this gap.

Use the [engine monitoring rules](../../deploy/k8s/monitoring.yaml) with Prometheus Operator and a private [kube-state-metrics](https://github.com/kubernetes/kube-state-metrics) scrape. Preserve the exported workload `namespace`, `statefulset` and `pod` labels. Keep a distinct `cluster` label when querying multiple clusters. Match the three `namespace="inferia-models"` selectors in `inferia.placement` to `K8S_NAMESPACE` before applying the file. Check that Prometheus selects this rule and that Alertmanager routes warnings to the on-call operator.

- **InferiaPodUnschedulable** fires after five minutes of scheduler rejection. Inspect `FailedScheduling` for insufficient CPU, memory, GPU resources, placement constraints or storage. Check the whole request before adding hosts.
- **InferiaReplicaShortfall** fires after 15 minutes with fewer ready replicas than desired. The value is the missing count. A value of two can mean one ready out of three. Check StatefulSet events for `FailedCreate` and namespace quota first, then look for unbound volumes, image failures or slow startup. Tune the delay to measured cold starts.

Set `WORKLOAD` to the StatefulSet name and `POD` to a pending pod if one exists. Run these read-only checks in the serving cluster.

```sh
kubectl -n "$K8S_NAMESPACE" get statefulset "$WORKLOAD"
kubectl -n "$K8S_NAMESPACE" describe statefulset "$WORKLOAD"
kubectl -n "$K8S_NAMESPACE" get pods -l "inferia-instance=$WORKLOAD"
kubectl -n "$K8S_NAMESPACE" describe pod "$POD"
```

Verify that Prometheus returns both [StatefulSet gauges](https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/workload/statefulset-metrics.md) `kube_statefulset_replicas` and `kube_statefulset_status_replicas_ready` for that workload. Test [`kube_pod_status_unschedulable`](https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/workload/pod-metrics.md) in staging during a placement failure. Missing metrics leave these alerts silent. Monitor the exporter separately. Confirm readiness recovers and the alerts clear after restoring capacity.

## Size the control plane

The [Kustomize example](control-plane.md) scales the web API from two to six replicas against existing HTTPS inference sites. It keeps one controller. At the maximum replica count include the extra database connections during a rolling upgrade.

Budget database connections **across every process**. The web process defaults to eight pooled connections and zero overflow. Orchestration defaults to two through twenty. The enabled hosted extension uses up to eight more per web process. That is 36 pooled connections for one unified installation with hosted accounts. Allow extra slots for direct queries, setup, migrations, reporting, failover and administrative recovery. Keep the total below the server's usable connection limit. Use `DATABASE_POOL_SIZE`, `DATABASE_MAX_OVERFLOW` and `ORCHESTRATION_DB_POOL_MIN` and `ORCHESTRATION_DB_POOL_MAX` to adjust each component. Check the independent Redis limit and wait budget in [the sample environment](../../.env.example).

Run the control APIs on a private network. Use TLS, narrow allowed origins, trusted proxy addresses, separate worker and user signing secrets, encrypted logs and a secret manager. Set `INFERIA_WORKER_JWT_SECRET` on every orchestration instance before enrolling workers. Changing it affects active registrations. Restrict Docker socket access to dedicated trusted hosts. Avoid recording prompts unless retention and consent are defined. Keep PostgreSQL backups and rehearse restoring the ledger together with the serving data.

The default Compose topology has one orchestration process. Worker WebSockets are local to the process that accepted them. Keep that process responsible for its workers. Do not round-robin worker management traffic across independent registries. For horizontal serving, place replicas behind the cluster gateway and load-test additional web replicas with shared database and Redis budgets. Cross-process quotas, access-cache expiry and active stream draining need site-specific tests. Control-plane failover is a separate release gate.

## Isolate dashboard queries

[OpenAI's PostgreSQL scaling account](https://openai.com/index/scaling-postgresql/) describes the benefit of isolating expensive reads, pooling connections and avoiding redundant writes. Inference creates log rows and counter updates even when the same model is served repeatedly. Adding read replicas cannot increase the primary's write capacity.

Each web process admits at most `INSIGHTS_CONCURRENCY=2` simultaneous Insights requests by default. The limit is capped at one below the primary pool size, with a minimum of one. A one-connection pool cannot reserve capacity. Excess requests receive 503 with a retry interval. `INSIGHTS_TIMEOUT_MS=5000` bounds the handler and its SQL. Both settings apply to all Insights routes. Their transactions are read-only and the limits expire with the transaction.

The dashboard sends one report at a time per tab. If a chart fails, request history still loads independently. Check the reporting rejection counter before raising concurrency. A busy reporting service should leave database capacity available for inference.

By default reports share the bounded primary pool. To offload Overview performance, summary, time series and top model reports, supply `INSIGHTS_DATABASE_URL` to the web process from a secret store. Use a dedicated read-only role on a replica of this exact database. Grant only the columns needed in `model_deployments` and `inference_logs`. The optional reader adds up to the configured concurrency in connections, with zero overflow. An unhealthy reader returns 503. The application never redirects its work to the primary on failure.

Authorization, placement, quota changes, credit settlement, individual logs, IP addresses and filters stay on the primary. Replicated totals can lag. Monitor replication delay at the database and exclude stale replicas at the service level. Alert on `inferia_reports_rejected_total` and track `inferia_reports_active`. Rehearse losing a reader during a burst and confirm that a writer outage fails readiness. Use a managed failover endpoint or an established database operator for primary promotion. Inferia does not promote a standby.

New installations index the request log ID through its primary key. Older installations may also have `ix_inference_logs_id`. Verify the catalog, usage and dependencies before retiring a duplicate in a separate maintenance change. No existing index is dropped on upgrade. Monitor dead tuples, vacuum delay, WAL production, disk growth and lock wait times. Define an archive policy before opening a high-volume service.

## Keep database writes bounded

The unified web process uses separate writers for daily usage and request logs. Each writer holds up to two batches including the one being committed. The default is 64 events per batch with up to 4 ms to gather a partial batch. Set `INFERIA_ACCOUNTING_BATCH_SIZE` from 1 to 256 and `INFERIA_ACCOUNTING_WAIT_MS` from 0 to 50. A size of one disables grouping. Waiting producers apply backpressure. Include this time plus database latency when setting request limits.

Daily increments with the same date, key and model are summed before PostgreSQL takes row locks. Redis gets individual updates for quota decisions. Each request still has its own log row. The number of rows and the retention budget scale with traffic. Request payloads are omitted when log encryption is unavailable. New organizations default to metadata only. Existing settings survive the upgrade, including enabled settings inherited from earlier defaults. Review **Organization** before rollout. Disabling capture leaves historical records intact.

Scrape `/inf/metrics` on the private listener. Alert on any increase in `inferia_accounting_events_total{result="failed"}` and a sustained rise in `inferia_accounting_pending`. Compare committed events to `inferia_accounting_flushes_total` for effective batch size. Database rejects can isolate an invalid row. A connection failure during commit has an uncertain outcome and is never blindly replayed. Graceful shutdown drains pending work. Process loss can still lose operational records. The [prepaid ledger](distribution.md) settles independently in its own transactions.

Use the [capacity worksheet](capacity.md) and [load test guide](load-testing.md) for multiple sites. Size each database and Redis installation independently. Keep an account and its spendable balance in one authoritative installation. No global quota or balance is synchronized between independent installations.

## Upgrade and rollback

**Before upgrading an Akash installation**, inventory active leases and verify billing and closure with the provider. The old sidecar reported simulated status and close results for real operations. The bundled Akash provider registration has been removed. Legacy sidecar routes now return HTTP 410. Remove `akash` from the enabled list after reconciling existing resources. Do not assume deleting an inventory row closes a lease. Connect replacement capacity through a worker site or managed endpoint.

Build the [worker from this checkout](../../apps/worker/README.md#connect-a-gpu-host) for its updated dependencies and connection health check. Use Docker Engine with API 1.40 or later. New installations use the local worker by default. Replace previously configured upstream images explicitly. The release workflows build and scan the application and worker together. Check both revision labels, retain the registry digests and use an immutable tag for remotely provisioned hosts.

1. Snapshot PostgreSQL and verify a restore. Record provider IDs, running deployments, current worker images and mounted file permissions. Grant the new app UID 10001 access to the required volumes. Enable every provider needed for running resources before replacing the app.
2. Reconcile historical organization-wide keys and policies against audit history. A migration cannot recover a previously lost deployment scope. Revoke unexplained access. Recreate or verify older autoscaler children before turning on prefix routing.
3. [Drain traffic](control-plane.md) and pause writes. Run `inferiallm migrate` once with the same explicitly selected extensions as runtime. The [migrations](../../src/infra/schema/migrations) convert provider IDs to checked text, add trusted replica parents, revoke keys on deployment removal, and widen daily counters to 64 bits. The directory migration also builds `ix_deployment_org_page` concurrently. Check free disk and index validity if interrupted. The payload logging migration changes the default for new organizations only. Conversions may rewrite tables and take exclusive locks. Plan maintenance time using a restored production-sized copy.
4. Start one instance. Verify access from two organizations, a scoped key, deployment readiness and both stream modes. After testing a new denial, allow for the gateway and inference authorization cache lifetimes. Verify Redis and PostgreSQL counter deltas against successful requests. For paid traffic, reconcile the separate ledger too.
5. Roll traffic out gradually. To roll back, stop new requests, drain streams and preserve outstanding holds and audit records. Restore the tested application and matching schema snapshot in an isolated environment first. Reconcile writes since the snapshot before routing traffic back. Never silently discard a grant or replay a paid request.
