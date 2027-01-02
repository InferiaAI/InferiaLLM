# Serve vLLM on Kubernetes

For a complete installation using eight GPU servers, follow the [fleet walkthrough](fleet.md). Use this reference for custom deployments.

Use this path when a cluster already manages the GPU fleet. The adapter uses the Kubernetes API in one operator-selected context and namespace. The same configuration works with a private data center or a managed cluster. The provider's API keys and SDK stay outside the application.

The built-in [engine recipe](../../src/orchestration/recipes/engines.yaml) supplies the image, port, cache path and default resources. The optional [cluster profile](../../deploy/k8s/vllm-profile.yaml) controls placement, scaling bounds and CPU cache offload for vLLM. Omit the profile to keep the existing gateway-only autoscaler and engine defaults.

## 1. Prepare a serving namespace

Use Kubernetes 1.32 or later with [automatic claim deletion](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/#persistentvolumeclaim-retention) enabled. Use a dedicated namespace with GPU device plugins, a dynamic storage provisioner and a NetworkPolicy that limits engine ingress to the gateway, monitoring and any commissioned scheduler. Keep engine Services internal. Give only trusted administrators permission to deploy containers. Set namespace quotas for GPUs, storage and memory across all deployments.

Install the Kubernetes extra in the same environment as orchestration. From the repository root in a virtual environment, run

```bash
python -m pip install -e '.[k8s]'
python -m providers.k8s.profile deploy/k8s/vllm-profile.yaml
```

The second command validates the YAML locally without loading kubeconfig. Copy the file into an operator-managed directory, then configure the orchestration process. Mount the files read-only if using containers.

```bash
export INFERIA_COMPUTE_PROVIDERS=worker,k8s
export K8S_NAMESPACE=inferia-models
export K8S_SERVICE_TYPE=ClusterIP
export K8S_MODEL_LOAD_TIMEOUT_SECONDS=1800
export INFERIA_K8S_PROFILE_FILE=/etc/inferia/vllm-profile.yaml
export INFERIA_DEPLOYMENT_RECIPES_FILE=/etc/inferia/recipes/approved.json
export KEDA_PROMETHEUS_ADDRESS=http://prometheus.monitoring.svc.cluster.local:9090
```

Start with the [empty catalog](../../deploy/recipes/approved.json) at the configured path. Keep it read-only for the controller. The [managed control plane example](control-plane.md) has no Kubernetes credentials or serving API access. For direct provisioning, use a controller with a dedicated service account, API access and the namespace Role below.

Use the pod service account in-cluster. For an external control plane, supply a trusted kubeconfig with `K8S_CONFIG_PATH` and select its context with `K8S_CONTEXT`. Standard `KUBECONFIG` also works. Invalid explicit selections fail closed. Keep the context and namespace stable until all deployments using them have been removed. The gateway must resolve and reach the generated Service names. For local kind clusters see [the setup guide](containers.md#keep-local-kind-access-across-rebuilds).

To bind the [namespace Role](../../deploy/k8s/orchestration-role.yaml) to an existing orchestration service account, adapt these commands to your own namespace and account after verifying the kubectl context.

```bash
kubectl -n "$K8S_NAMESPACE" apply -f deploy/k8s/orchestration-role.yaml
kubectl -n "$K8S_NAMESPACE" create rolebinding inferia-orchestration \
  --role=inferia-orchestration --serviceaccount=inferia-system:inferia-orchestration
```

Dashboard node discovery additionally requires cluster-level `list` on `nodes`. The namespace Role grants no cluster-wide permissions. Restrict access to pod specs, events and logs, which can contain sensitive runtime information.

**Upgrade the Role before provisioning.** Orchestration needs Secret `create` and `delete` in the serving namespace. Each new workload with environment variables gets an immutable Secret. The container receives individual key references, including `HF_TOKEN` when supplied. Deprovisioning removes the Secret and its owning Service. Enable encryption at rest for Secrets. Use the exact recipe or profile image when sending private environment values. For an override, list its exact tagged image or digest in `K8S_ALLOWED_IMAGES`. Prefer digests. Registry and repository allowances alone cannot receive these values.

The gateway sends the deployment's own bearer credential, which vLLM reads from `VLLM_API_KEY`. Recreate legacy deployments without a credential and roll out new pods for existing models. Test that a direct unauthenticated request to a protected vLLM endpoint is denied. [vLLM authentication](https://docs.vllm.ai/en/v0.22.1/usage/security/) covers only some paths, and [local Ollama](https://docs.ollama.com/api/authentication) accepts unauthenticated calls. Keep both behind the gateway.

Adapt the [engine ingress policy](../../deploy/k8s/engine-network.yaml) before applying it. Verify your CNI enforces NetworkPolicy. Allow only trusted gateway and monitoring pods. These peers can reach all HTTP paths on the engine port. Add any trusted scheduler explicitly, check gateway egress separately and review other policies for overlapping grants.

```bash
kubectl -n "$K8S_NAMESPACE" apply -f deploy/k8s/engine-network.yaml
```

Ollama starts its server, pulls the model and runs an empty prompt to load it. Startup requires a successful load and an accessible model. A later eviction can still cause a cold request.

`K8S_MODEL_LOAD_TIMEOUT_SECONDS` controls the model startup probe and the controller's readiness budget together. Set a multiple of 10 between 60 and 21600 seconds. The default is 1800. Image pulls and volume preparation have a separate 2700-second allowance. Measure a cold start with the target weights and storage before choosing a shorter budget. Changing the setting does not update probes on existing pods.

### External control planes

Prefer ClusterIP. If the gateway cannot reach cluster DNS, set `K8S_SERVICE_TYPE=NodePort` and `K8S_NODEPORT_HOST=gpu-nodes.site.internal` on the controller. Use a stable private DNS name for a TCP load balancer or a managed set of healthy nodes. Omit the scheme and port. The adapter appends the [allocated NodePort](https://kubernetes.io/docs/concepts/services-networking/service/#type-nodeport). It rejects IP literals and never selects a node at random.

Allow only the gateway to reach the assigned ports over a protected network. The engine connection uses HTTP. Keep the DNS record or load balancer current as nodes change. Test a replacement node before draining the old one. Existing stored endpoints keep their original address until you reprovision. Remove obsolete node IPs from `UPSTREAM_ALLOWED_INTERNAL_HOSTS` after migration.

### Pre-stage images and weights

* **Images.** [Pre-pull](https://kubernetes.io/docs/concepts/containers/images/#pre-pulled-images) the exact recipe image on every eligible node, including replacements, or mirror it in a private registry. Verify `IfNotPresent` on the workload. [The GPU kind installer](../../deploy/gpu-kind.sh) already supports a pre-pull on its single node. The adapter does not distribute images across the fleet.
* **Offline vLLM weights.** The default control plane has a temporary 1 GB model cache. Before importing, mount persistent storage writable by the controller (UID 10001), set `INFERIA_MODEL_CACHE_DIR` to that mount and set `INFERIA_MODEL_CACHE_MAX_GB` above the size of all revisions to keep. Allow extra space for staging. Verify the files survive a controller restart. Set `INFERIA_MODEL_EGRESS=false` and `INFERIA_MODEL_MIRROR_BASE` to the private API base, for example `https://inference.internal/api` for the unified gateway. Permit model pods to reach that gateway for `GET` and `HEAD` on `/api/hf/`. Test a full weight download through the proxy. Stage the matching Hugging Face snapshot under `$INFERIA_MODEL_CACHE_DIR/import/<name>`, preserving `.cache/huggingface/download`. Use authenticated `POST /api/v1/models/import` with `format=hf`, `from=<name>`, `model_id` and the same 40-character `revision` as the deployment. Verify the cache reports `cached` and the correct commit. Replicas still copy weights to their individual volumes on first use. Direct Kubernetes Ollama deployments do not use this mirror.

## 2. Set placement and capacity

**Cap total GPU usage before deploying.** KEDA controls replicas per StatefulSet. The Kubernetes controllers can create additional pods without a new Inferia allocation. Apply the [GPU ResourceQuota](../../deploy/k8s/gpu-quota.yaml) as a cluster operator. Set `requests.<gpu_resource>` to the namespace budget for each accelerator type in use. Kubernetes [charges extended resources against requests](https://kubernetes.io/docs/concepts/policy/resource-quotas/#quota-for-extended-resources). The orchestration Role cannot raise this limit.

```bash
kubectl -n "$K8S_NAMESPACE" apply -f deploy/k8s/gpu-quota.yaml
kubectl -n "$K8S_NAMESPACE" describe resourcequota inferia-gpu-budget
```

For example, two one-GPU deployments scaling to three replicas each could request six GPUs. The example quota allows four in total. It applies across every pool in the namespace. For an independent pool budget, dedicate one serving namespace and one separately scoped orchestration installation to that pool. The adapter uses one operator-selected namespace per installation. Keep the combined replica floors inside the quota and allow room for upgrades. Test concurrent scale-out in staging and check StatefulSet events for `FailedCreate` if the quota blocks a new pod. Lowering a quota leaves existing pods running.

| Profile key | Effect |
| --- | --- |
| `gpu_resource`, `node_selector` | Select an advertised extended resource and eligible nodes. Use a selector when accelerator types differ. Discovery reports allocatable capacity before usage by other pods. Kubernetes chooses the node. |
| `image` | Optional digest-pinned image, for example an internally built vLLM image mirrored into the data center. A conflicting deployment image is rejected. Check the runtime, drivers, model and architecture together. |
| `storage_class`, `model_cache_gib` | Each replica gets its own ReadWriteOnce claim using the default storage class unless specified. Set the size in GiB to fit weights and temporary files. It takes precedence over deployment metadata. The default for approved launches is 50 GiB. Claims survive scale-in and are removed on deprovision. |
| `min_replicas`, `max_replicas` | Bounds per autoscaled StatefulSet. The example uses 1–3. Set a floor of at least two with capacity on separate nodes for redundancy. Host spreading is a scheduling preference. A fixed deployment starts one pod. |
| `max_unavailable` | Optional limit on simultaneous voluntary evictions per autoscaled deployment. Use 1 with a minimum of at least two replicas. The value must be a positive integer below the minimum. Apply the updated [Role](../../deploy/k8s/orchestration-role.yaml) before provisioning so the controller can create and remove the disruption budget. |
| `scale_down_seconds` | Stabilization interval for scale-in. The example uses 300 seconds. Choose a window that covers cold model loads and traffic variation. |
| `lmcache_cpu_gb` | Defaults to zero. A positive value enables per-GPU CPU offload with a digest-pinned LMCache image. |

For a single-node, multi-GPU replica the profile defaults tensor parallel size to the allocation. The product of `tensor_parallel_size` and `pipeline_parallel_size` must equal `gpu_per_replica`. Confirm the model supports this sharding. The profile supplies a bounded shared-memory mount, checks `/health`, disables service account token mounting and disallows a deployment-specific entrypoint. Use a separate deployment for each tenant trust boundary when the engine reuses KV caches.

## 3. Turn on queue-aware autoscaling

For an independently operated chat service that can tolerate cold starts, see [scale to zero](#optional-scale-to-zero-for-an-existing-chat-service).

For autoscaling, install [KEDA](https://keda.sh/docs/2.19/scalers/prometheus/) and expose a Prometheus query API reachable from KEDA. With [Prometheus Operator](https://prometheus-operator.dev/docs/developer/getting-started/), install the [engine monitor and alerts](../../deploy/k8s/monitoring.yaml) in the serving namespace. The second command installs the [gateway monitor and alerts](../../deploy/k8s/gateway-monitoring.yaml) for the [Kubernetes control plane](control-plane.md) in its default namespace.

```bash
kubectl -n "$K8S_NAMESPACE" apply -f deploy/k8s/monitoring.yaml
kubectl -n inferia-system apply -f deploy/k8s/gateway-monitoring.yaml
```

Ensure Prometheus selects both PodMonitors, both PrometheusRules and their namespaces. The control plane's default NetworkPolicy blocks monitoring. Permit ingress from the trusted Prometheus namespace **and** pod selector in the same peer to port `web`. Check Prometheus egress too. This port also serves management APIs. Restrict access to trusted scrapers and block public access to both metrics paths.

Scrape each process once. A load-balanced Service can switch between counters and duplicate scrapes inflate gateway demand. For standalone Prometheus, preserve `namespace` and `pod` and use the following targets. The bundled kind setup covers only the gateway.

| Target | Metric labels |
| --- | --- |
| Each web pod on `web` at `/inf/metrics` | Add `inferia_gateway="web"`. Preserve the application's `deployment` UUID. |
| Each vLLM pod on `http` at `/metrics` | Map `__meta_kubernetes_pod_label_inferia_instance` to `inferia_instance`. Preserve `engine` when present. |

Create a Kubernetes pool under **Compute pools**. Give its UUID to the infrastructure administrator. The administrator adds a tested vLLM entry to the [approved recipe catalog](recipes.md). Replace the placeholders with the actual pool UUID, model repository and immutable 40-character lowercase commit ID. The following example enables autoscaling. Omit `autoscaling` for a fixed single replica.

```json
{
  "version": 1,
  "recipes": [{
    "id": "support-chat",
    "name": "Support chat",
    "pool_id": "<pool_uuid>",
    "provider": "k8s",
    "source": "weights",
    "engine": "vllm",
    "model": "<organization/model>",
    "revision": "<model_commit>",
    "gpu_per_replica": 1,
    "autoscaling": {
      "max_replicas": 3, "in_flight_per_replica": 3,
      "p95_seconds": 10, "min_samples": 2
    }
  }]
}
```

Under **Deployments → New deployment → Deploy a recipe**, select the pool, review the approved revision and scaling targets, name the deployment and select **Deploy**. Automation uses the [operator API](../../src/orchestration/API.md#deploy-and-verify) to retrieve the reviewed ID and digest before submitting `POST /api/v1/deployment/deploy-recipe`. Keep the recipe's replica cap inside the cluster profile bounds.

Replicas start in parallel. Size the registry, model source and storage for simultaneous downloads. For new deployments, Kubernetes ties the StatefulSet, scaler and credentials to the generated Service. **Deleting that Service can stop inference and remove the model cache.** Use the deployment controls to retire a workload. Cache claims survive scale-in and are marked for deletion with the StatefulSet. After a cancelled launch, verify pods, claims and scaler resources disappear. [Cleanup](https://kubernetes.io/docs/concepts/architecture/garbage-collection/) runs asynchronously. Check for an orphaned Service if the controller stopped during launch.

The profile requires KEDA to accept the ScaledObject on creation. A failed create or Service lookup triggers workload cleanup. A successful create alone does not verify that metrics are arriving. The HPA uses the highest recommendation from the configured triggers.

- The engine trigger counts [running and waiting requests](https://docs.vllm.ai/en/v0.22.1/usage/metrics/) across pods of this StatefulSet. Two running and five queued with a target of three requests per replica call for three replicas before HPA stabilization, tolerance and capacity limits. If a discovered pod has no successful scrape, both gauges disappear from a discovered pod or an observed engine loses one gauge, the query returns no value. This can also happen during startup. KEDA reports a scaler error. The gateway and scheduled triggers remain independent. An entirely undiscovered pod can escape both gauges. Compare scrape targets with the pod inventory. Use a Prometheus source scoped to the serving cluster.
- The gateway trigger uses in-flight requests when p95 completion time and sample count exceed their thresholds in the last two minutes. With the example settings this requires p95 over 10 seconds and more than two estimated completions. These guards apply only to this trigger.

New ownership rules and scaling queries take effect on new deployments. Redeploy existing workloads in stages to adopt them. Editing the profile or catalog leaves existing ScaledObjects unchanged. Approve a revised recipe and perform a controlled redeployment to change targets. Kubernetes may leave pods Pending if no GPU or suitable volume is available. Node autoscaling is configured independently by the cluster operator.

## 4. Verify before admitting traffic

```bash
kubectl -n "$K8S_NAMESPACE" get statefulset,pods,svc,pvc,scaledobject,hpa
kubectl -n "$K8S_NAMESPACE" describe scaledobject "$WORKLOAD"
```

Set `WORKLOAD` to the generated StatefulSet name before the second command. Confirm the intended number of ready replicas and a Ready scaler. Check Prometheus targets against the pod inventory. Scrape failure alerts only cover discovered targets. Compare both ScaledObject queries in Prometheus against `vllm:num_requests_running` and `vllm:num_requests_waiting` during a controlled test. Check access through `POST /inf/v1/chat/completions` using a scoped API key and the deployment name.

### Prepare for a daily peak

If traffic normally rises at 08:00 UTC and the slowest measured start takes 15 minutes, request extra capacity early. For the [32-GPU fleet](fleet.md), add this block to the operator profile before deploying.

```yaml
warm_window_utc:
  start: "07:40"
  end: "11:00"
  replicas: 12
```

This raises the requested minimum from four to twelve replicas every day. Demand can still raise it to 24. After 11:00 the usual demand signals and scale-down delay apply. Times use UTC and can cross midnight. The window applies to every autoscaled workload using this profile. Check the combined GPU and storage budget. A recipe ceiling below the window is rejected.

The [KEDA cron trigger](https://keda.sh/docs/2.19/scalers/cron/) shares the existing scaler. Check desired and ready counts before traffic arrives. Leave the window out for demand-only operation. Keep at least one warm replica because the engine demand signal needs running pods.

### Test the targets

In staging, increase concurrency on one replica with representative prompt lengths, output lengths and cache hit rates. Measure p50, p95 and p99 first-token, inter-token and completion latency, tokens per second, errors and queue recovery. Choose `in_flight_per_replica` below the concurrency where a target first fails. Use [capacity planning](capacity.md) to check the floor, ceiling and failure reserve. Test a ten-minute steady run, a one-minute burst at twice the target rate, pod loss, missing metrics, failed startup and scale-in with active streams. Extend the test beyond cold-start and stabilization times. Confirm Alertmanager delivers and clears a test alert.

### Verify stream draining

New pods using a cluster profile or the standard `vllm/vllm-openai:v0.22.1` entrypoint get a 120-second [termination grace period](https://kubernetes.io/docs/concepts/workloads/pods/pod-termination/). The `preStop` hook waits five seconds for endpoint removal to propagate. For private images in a profile, Kubernetes handles the wait without a shell. With the standard entrypoint, [vLLM's `--shutdown-timeout 90`](https://docs.vllm.ai/en/v0.22.1/cli/serve/) gives active requests up to 90 seconds to finish after SIGTERM. Other images keep their own shutdown settings. Test them before rollout.

Check `kubectl -n "$K8S_NAMESPACE" get pdb` before maintenance. A disruption budget protects voluntary evictions. It cannot prevent node failure, direct deletion or autoscaler scale-in. Reserve a compatible spare host and check whether the storage class allows the replacement to mount its cache there. A node-local claim can leave a pod waiting for the original host. [Rehearse a drain](simulation.md#test-a-four-node-kubernetes-fleet) before trying it in staging.

In staging, run two ready replicas and keep an active stream on the replica selected for scale-in. Verify that new requests reach the surviving replica and that the original stream receives its final `[DONE]` within the drain window. Check both the client and engine logs. A forced deletion, node loss or a stream that outlasts the timeout can interrupt generation. For longer requests, route new traffic away and wait for active requests to finish before planned maintenance.

To roll back, route traffic to the previous tested deployment, drain in-flight requests and remove the new deployment through Inferia. Verify its ScaledObject, StatefulSet, Service and cache claims are gone. Restore the previous profile before reprovisioning. Check the storage class reclaim policy for retained volumes.

## 5. Tune service objectives

The example latency and error alerts evaluate five-minute windows and require a sustained breach for five minutes. Adapt the windows, thresholds and sample floors to measured traffic. Low-volume deployments need synthetic probes. Use `deployment` to find the gateway series and the corresponding StatefulSet name (`inferia_instance`) to find the engine series.

| Signal | Operator action |
| --- | --- |
| Gateway queue or edge 429s while vLLM is idle | Check per-process `UPSTREAM_PER_DEPLOYMENT_MAX_IN_FLIGHT` and `UPSTREAM_GLOBAL_MAX_IN_FLIGHT` across web replicas. An early admission cap can hide demand from both triggers. |
| vLLM waiting for five minutes | Check `vllm:num_requests_waiting_by_reason`. For `capacity`, compare HPA desired and ready replicas, quota, PVCs and available GPUs. For `deferred`, investigate KV transfers or adapter limits. Increase the warm floor if model loading exceeds the burst duration. |
| Fewer than 95% of observed streams reach first token within 2s, with at least 20 observations | Compare gateway and engine latency. Check queueing and long prompts if both are slow. Check gateway overhead and upstream buffering if only the gateway is slow. |
| vLLM p95 inter-token time over 50ms, with at least 100 observations | Check batch size and cache pressure. Retest with lower per-replica concurrency. |
| Logged 5xx share above 1% among at least 100 logged 2xx and 5xx responses | Compare edge and gateway errors. Check upstream readiness and recent rollouts. |

Define the SLA at the client boundary. For example, a 99.9% success objective over 30 days permits 1,000 failures per million eligible requests. Agree on the request limits, deadlines, exclusions and handling of cancellations. Count in-budget overload rejections, timeouts and broken streams, including streams that started with HTTP 200. Gateway metrics can miss early failures and streams without a first token. Retain independent edge and client measurements beyond the reporting window before committing to a service level.

## Optional scale to zero for an existing chat service

An occasional workload can release all its model replicas between requests. The [KEDA HTTP Add-on](https://keda.sh/http-add-on/0.16/user-guide/autoscale-an-app/) stays online, holds the first request and asks KEDA to start a replica. It forwards the original request when the pod is ready. Use a warm floor if loading the model would miss your first-token target.

This is a separate **external deployment** for an operator-owned Kubernetes Deployment. Keep the built-in profile at one or more replicas. Its Prometheus trigger needs live pods. Never attach a second scaler to an Inferia-managed workload. GPU quota and node availability still limit wake-up.

### Prepare the private route

The [example](../../deploy/k8s/scale-to-zero/) uses the following names. Change them together if your site differs.

- Start with one healthy replica of `Deployment/chat-engine` in `inferia-cold`. Give its pods the label `app.kubernetes.io/name: chat-engine`. Keep this namespace, its Services and all route definitions writable only by trusted operators. Remove competing HPA or GitOps replica overrides. Reserve quota for three replicas and pre-stage the weights.
- Serve **HTTPS** on port 8000 with an upstream bearer key and a readiness probe for `HTTPS /health` that passes only when the model is loaded. For vLLM, use `VLLM_API_KEY` from a Secret and mount the engine certificate and private key for `--ssl-certfile` and `--ssl-keyfile`. The [interceptor connects over TLS](https://github.com/kedacore/http-add-on/blob/v0.16.1/interceptor/middleware/routing.go) to `chat-engine.inferia-cold`. The engine certificate needs that DNS name.
- Issue a **different** certificate for `chat-proxy.inferia-cold.svc.cluster.local`. The gateway must trust its issuer. If needed, mount a combined CA bundle including the usual trusted roots and set `SSL_CERT_FILE` in the gateway. Keep certificate verification enabled.
- Use a dedicated HTTP Add-on installation. The example limits route discovery to `inferia-cold`. No other route may match this host, including wildcard routes. Check that your network plugin enforces policies and that other policies do not widen access.

The commands assume a new installation, the prepared engine above and a verified cluster context. Reuse a compatible existing KEDA installation. The [HTTP Add-on security release](https://github.com/kedacore/http-add-on/releases/tag/v0.16.1) pairs chart 0.16.0 with image tag 0.16.1, set in the values file.

```bash
cd deploy/k8s/scale-to-zero
helm repo add kedacore https://kedacore.github.io/charts
helm install keda kedacore/keda --version 2.21.2 -n keda --create-namespace --wait
kubectl -n keda create secret tls cold-proxy-tls --cert=/etc/inferia/proxy.crt --key=/etc/inferia/proxy.key
kubectl -n keda create configmap cold-backend-ca --from-file=ca.crt=/etc/inferia/engine-ca.crt
kubectl apply -f network.yaml
helm install keda-http kedacore/keda-add-ons-http --version 0.16.0 \
  -n keda -f http-values.yaml --wait
kubectl apply -f route.yaml
kubectl -n inferia-cold wait --for=condition=Ready interceptorroute/chat --timeout=90s
```

Supply certificate paths outside the checkout. The [network policy](../../deploy/k8s/scale-to-zero/network.yaml) admits TLS from the gateway and admin queries from the scaler. Permit gateway egress to cluster DNS and the `keda-http` interceptor pods in `keda` on TCP 8443. Allow interceptor egress to engine pods on 8000. Verify that unrelated pods cannot reach either service and that the plaintext proxy port 8080 is blocked.

### Test warm, then activate

1. Add only `chat-proxy.inferia-cold.svc.cluster.local` to `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. Leave `EXTERNAL_PROXY_URL` empty. Register an [external OpenAI-compatible deployment](gateway-routing.md) using `https://chat-proxy.inferia-cold.svc.cluster.local:8443`, the exact served model ID and the engine key. This DNS alias preserves the HTTP Host used for routing.
2. Keep access private. Confirm a real chat response through `POST /inf/v1/chat/completions` with an Inferia key. Check an invalid engine key is rejected and an unrelated Host receives 404. Only the chat and model-list path prefixes are routed. Probe pod health directly. Periodic model-list calls through the proxy will keep it awake.
3. **Create the [ScaledObject](https://keda.sh/docs/2.21/reference/scaledobject-spec/) last.** The external scaler needs the route to discover its concurrency metric.

```bash
kubectl apply -f activate.yaml
kubectl -n inferia-cold wait --for=condition=Ready scaledobject/chat --timeout=90s
kubectl -n inferia-cold get deployment,scaledobject,hpa,pods
```

The example targets three concurrent requests per replica, caps replicas at three and uses a five-minute idle cooldown. Confirm zero pods, then send a single new chat request. Measure the full cold start through the gateway, including the first token and final stream event. Repeat with unavailable capacity and a burst.

Each interceptor replica holds up to eight waiting requests. [The interceptor](https://keda.sh/http-add-on/0.16/reference/interceptorroute/) rejects overflow with 503 and returns 504 if readiness exceeds 35 seconds. The 15-second response-header limit starts after forwarding. The 55-second total deadline includes generation and can interrupt a stream. Adjust these limits to measured load times and output lengths. Keep `UPSTREAM_HTTP_TIMEOUT_SECONDS` (default 60), ingress and client deadlines above the route deadline. Avoid automatic retries of generation requests.

**Rollback.** Stop admitting new work and drain active streams. Run `kubectl delete -f activate.yaml`. Verify the original replica count is restored and a warm request succeeds. To remove the route, disable the external deployment first, then delete `route.yaml`. Remove dedicated add-on resources, access grants and certificates only after their last consumer is gone.

For a disposable CPU check on Linux with Docker, kind, kubectl, Helm, OpenSSL and curl, run `bash deploy/k8s/scale-to-zero/smoke.sh` from the repository root. It creates a private test cluster and deletes it on exit. It exercises routing and wake-up with a delayed HTTPS test server. Verify GPU loading, policy enforcement and the complete Inferia gateway path on your own staging cluster.

## Optional cache and routing integrations

**LMCache.** Build and test an image containing compatible vLLM and [LMCache](https://docs.lmcache.ai/getting_started/quickstart/offload_kv_cache.html) versions. Set the profile's `image` to its full digest and `lmcache_cpu_gb` to a positive integer. The adapter configures `LMCacheConnectorV1` with `kv_both` and adds the offload budget per GPU to the pod memory request and limit. Check the runtime's locked-memory limit and compare cold and repeated prompt latency and cache hit rates. This option keeps CPU cache local to the pod. It does not set up shared remote storage.

**llm-d.** The normal Service uses Kubernetes connection balancing. To route each request by cache locality, install an [llm-d router](https://github.com/llm-d/llm-d-router) and a compatible Gateway API implementation. The [InferencePool example](../../deploy/k8s/inference-pool.yaml) selects a single workload using the [GAIE v1 API](https://gateway-api-inference-extension.sigs.k8s.io/api-types/inferencepool/). Set its selector to the generated StatefulSet name and check the model port, endpoint picker Service and port. If the router chart owns the pool, configure these values there. Attach a dedicated HTTPRoute to the pool and register the authenticated gateway URL as an external OpenAI-compatible endpoint in Inferia, with the engine's served model ID. Private external endpoints require the exact host in `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. Send traffic to this deployment to use llm-d. Reconcile the selector when replacing a workload. Keep one owner for replica scaling and protect the direct engine path from public access.

### Publish cache events for an llm-d router

Use this option when many requests share long prefixes and a model has multiple replicas. It adds a [vLLM event publisher](https://docs.vllm.ai/en/v0.22.1/api/vllm/config/kv_events/) to each new vLLM pod in this profile. It leaves the HTTP Service unchanged. The router, tokenizer and Gateway are separate installations. Keep the option off for the default Service path.

1. **Isolate the pods first.** Apply the engine policy above and confirm that the cluster enforces it. The event stream can contain prompt token IDs and has no client authentication. Treat subscribers as privileged. Check for other policies granting broad access, since Kubernetes combines grants. Never publish TCP 5556 through a Service, Ingress or load balancer.
2. **Enable the publisher.** Set `llm_d_kv_events: true` in the operator profile, validate it and deploy a new workload. Use one served model ID per pod, such as `Qwen/Qwen3-4B`. The adapter enables prefix caching and rejects an explicit opt-out, LMCache offload, an HTTP port of 5556 or an unapproved image. Use the recipe image or a digest-pinned profile image. Only the model credential and configured site mirror may override the pod environment.
3. **Restrict the subscription.** Copy the [event policy](../../deploy/k8s/llm-d-events-network.yaml). Set the exact workload name, router namespace and both router pod labels from your installation. Use a unique policy name per workload. Apply it in the model namespace and permit matching router egress. Verify only the trusted router can reach each pod on TCP 5556. Separately allow the selected Gateway data plane and required router scrapers to reach the engine's named `http` port.
4. **Match the router to the pods.** Follow the [llm-d precise routing guide](https://llm-d.ai/docs/well-lit-paths/foundations/precise-prefix-cache-routing) for a compatible, pinned router chart and tokenizer pool. Match the served model, weights revision, vLLM version, chat template and rendering flags. Set `blockSizeTokens` to the actual engine cache block size. Enable `precise-prefix-cache-producer` with `kvEventsConfig.discoverPods: true`. Each pod publishes on `tcp://*:5556` with topic `kv@<pod-ip>:<http-port>@<served-model>`. Kubernetes supplies the [pod IP](https://kubernetes.io/docs/concepts/workloads/pods/downward-api/) at startup. Use an IPv4 pod network and match the router topic filter. Leave replay and snapshot ports unset. This profile publishes live events only.
5. **Test the routed endpoint.** Use the InferencePool, HTTPRoute and external endpoint above. Ensure the Gateway forwards the deployment bearer credential to vLLM. Send a long repeated prefix and then distinct prompts via that endpoint. Check event receipts for every pod, engine cache hits, first-token latency and queue depth against a direct run. Verify pod replacement and router restart under load. A restarted router misses earlier cache entries until they are evicted and stored again. The upstream guide assumes a single router replica. Confirm recovery and availability before enabling customer traffic.
