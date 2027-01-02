# Run a chat service on 32 GPUs

This walkthrough starts with **eight existing four-GPU servers** in one Kubernetes cluster. It ends with one private model name, `support-chat`. Use a fresh staging namespace and a private copy of the configuration. The example makes no assumption about how many requests a GPU can serve.

If you have dedicated Linux servers without Kubernetes, [install the worker](../../apps/worker/README.md) on each host. If someone else runs the model, [connect their endpoint](enterprise.md#3-connect-capacity-once). Both routes use the same gateway and access controls.

## 1. Check the servers

Use eight matching hosts with enough memory for one [Qwen3 8B](https://huggingface.co/Qwen/Qwen3-8B/tree/b968826d9c46dd6066d109eabc6255188de91218) copy per GPU. Test on the actual GPU type. The weights alone take about 16.4 GB per copy. Leave room for the engine, active conversations, system memory and downloads.

The cluster needs the GPU device plugin, working storage, network policy enforcement, the resource metrics API, KEDA, Prometheus Operator and a private gateway. Prepare PostgreSQL and Redis and create dedicated `inferia-system` and `inferia-models` namespaces. Confirm the current context before making changes. Set the `inferia.ai/fleet=chat` label only on the selected hosts through your node manager.

```sh
kubectl config current-context
kubectl get nodes -l inferia.ai/fleet=chat \
  -o 'custom-columns=NAME:.metadata.name,GPUS:.status.allocatable.nvidia\.com/gpu,CORDONED:.spec.unschedulable'
kubectl get storageclass
kubectl get crd scaledobjects.keda.sh podmonitors.monitoring.coreos.com prometheusrules.monitoring.coreos.com
```

Check for eight Ready, schedulable hosts reporting four allocatable GPUs each. Subtract resources already requested by other pods. A label selects hosts. It gives no exclusivity. Use a dedicated node group or cluster scheduling policy to keep spare capacity available. For rented hardware, set node-group limits and replenishment with the cloud operator.

## 2. Prepare the installation

Copy [deploy/k8s](../../deploy/k8s/) to a private site directory, preserving `control-plane/` and `fleet/` as siblings. Set `SITE` to that directory. From the repository root, build the image with the Kubernetes adapter. Publish it to your private registry and set `IMAGE` to the tested digest reference.

```sh
docker build -f deploy/Dockerfile --target unified \
  --build-arg INFERIA_BUILD_EXTRAS=k8s -t inferiallm:site .
```

1. In `control-plane/kustomization.yaml`, set the image repository and digest, console origin and Redis address. Complete [bootstrap and secrets](control-plane.md#2-bootstrap-once-and-supply-credentials). The [fleet overlay](../../deploy/k8s/fleet/kustomization.yaml) selects Kubernetes and mounts the profile. Leave `control-plane/approved.json` empty until a pool exists. No managed endpoint plugin is required.
2. In `fleet/controller-access.yaml`, replace `192.0.2.20/32` and port 443 with the API destination seen by your network plugin. Verify DNS, PostgreSQL, Redis, ingress and monitoring selectors in all policies. The overlay replaces the base's external model address. The trusted Prometheus pods can reach the web port. Restrict metrics paths at ingress.
3. Review [profile.yaml](../../deploy/k8s/fleet/profile.yaml) and [quota.yaml](../../deploy/k8s/fleet/quota.yaml). The namespace allows 24 GPUs and 24 claims of 50 GiB each. The eight remaining GPUs are headroom only if other workloads leave them free. Claims survive scale-in. At peak this budget leaves no room for a second model or parallel release. Plan a separate staging budget for upgrades.
4. Pre-stage the pinned engine image and allow model pods to download the pinned revision from an approved source. For an offline site, [configure persistent storage and the private model mirror](kubernetes.md#pre-stage-images-and-weights) first. The sample controller's temporary 1 GB cache cannot hold this model. The controller's network policy blocks remote model metadata checks. Verify the exact revision loads on a real model pod. Confirm the storage class can reattach a volume on a replacement host.

## 3. Connect the controller

Run the following from a shell with `kubectl`, `jq` and an [installed controller environment](kubernetes.md#1-prepare-a-serving-namespace). Review the rendered configuration before applying it.

```bash
set -euo pipefail
: "${SITE:?path to the private k8s directory}" "${IMAGE:?registry image with digest}"
ns=inferia-system
models=inferia-models
python -m providers.k8s.profile "$SITE/fleet/profile.yaml"
kubectl kustomize "$SITE/fleet" > "$SITE/rendered.yaml"
kubectl apply --dry-run=server -f "$SITE/rendered.yaml"
```

Stop if any placeholder addresses or image tags remain in active configuration. Apply the namespace controls before creating pods. The controller can create workloads and Secrets in the serving namespace. Keep unrelated secrets and privileged service accounts out of that namespace.

```bash
kubectl -n "$models" apply -f "$SITE/orchestration-role.yaml" \
  -f "$SITE/engine-network.yaml" -f "$SITE/fleet/quota.yaml" -f "$SITE/monitoring.yaml"
kubectl -n "$models" create rolebinding inferia-orchestration \
  --role=inferia-orchestration --serviceaccount="$ns:inferia-orchestration" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$ns" apply -f "$SITE/gateway-monitoring.yaml"
kubectl apply -f "$SITE/rendered.yaml" -l inferia.ai/phase=access
```

Dashboard discovery requires permission to list **all node objects in this cluster**. Have the cluster owner review and explicitly apply [discovery.yaml](../../deploy/k8s/fleet/discovery.yaml) for this path. If that access is inappropriate, use a [managed endpoint](control-plane.md) or provision the pool through the operator API with an approved resource ID.

```bash
kubectl apply -f "$SITE/fleet/discovery.yaml"
kubectl auth can-i list nodes --as=system:serviceaccount:inferia-system:inferia-orchestration
job=$(kubectl set image --local -f "$SITE/control-plane/migrate.yaml" migrate="$IMAGE" -o yaml \
  | kubectl -n "$ns" create -f - -o name)
kubectl -n "$ns" wait --for=condition=complete "$job" --timeout=16m
kubectl apply -k "$SITE/fleet"
kubectl -n "$ns" rollout status deployment/inferia-orchestration --timeout=4m
kubectl -n "$ns" rollout status deployment/inferia-web --timeout=5m
```

In **Compute pools → New pool**, choose **Kubernetes**, select the matching GPU resource, review the GPU count per host and create the pool. The selected row describes the hardware. The profile's node selector controls placement across the fleet. A pool record alone allocates nothing. Copy the pool ID from **Deployments → New deployment → Deploy a recipe**.

## 4. Approve and launch the model

Set `POOL_ID` to the pool UUID from the previous step. This procedure deliberately stops if the catalog already contains recipes. For an existing site, [merge and review the catalog](recipes.md#test-and-publish) instead.

```bash
: "${POOL_ID:?copy the Kubernetes pool UUID}"
catalog="$SITE/control-plane/approved.json"
jq -e '.version == 1 and .recipes == []' "$catalog" >/dev/null
candidate=$(mktemp "$SITE/control-plane/approved.XXXXXXXX")
jq --arg pool "$POOL_ID" '.recipes[0].pool_id = $pool' "$SITE/fleet/recipe.json" > "$candidate"
python -m orchestration.recipes.approved "$candidate"
mv "$candidate" "$catalog"
kubectl apply -k "$SITE/fleet"
kubectl -n "$ns" rollout status deployment/inferia-orchestration --timeout=4m
```

Review the exact revision and settings in **Deploy a recipe**. Choose **Qwen3 8B chat**, name it `support-chat` and select **Deploy**. Inspect placement and scaling.

```sh
kubectl -n "$models" get statefulsets,pods,pvc,scaledobjects,hpa -o wide
kubectl -n "$models" describe resourcequota inferia-gpu-budget
```

Wait for four ready copies on separate hosts and a Ready scaler. Placement is a preference. Investigate pending pods, missing claims, image pulls and GPU limits before sending traffic. Try a prompt in **Sandbox**, then use the [streaming request](../../README.md#send-a-request). Check that the engine rejects unauthenticated calls.

## Read the service signals

**Overview** compares a selected model's response to changes in demand. **Usage** shows logged requests and how many successful streams had usable timing. A p95 of two seconds means 95% of the measured requests took at most two seconds. Verify coverage before reporting a service objective.

| Signal | What it answers | What to check next |
| --- | --- | --- |
| First token | How long did the caller wait for text? | Compare the gateway with the engine's queue and first-token times. |
| Time per output token | How steadily did replies continue? | The gateway estimates the average after first text for each measured stream. Compare the engine's individual token gaps to find stalls. |
| Tokens per second | How fast was a typical stream, and how much did the fleet produce? | Separate median stream speed from all output tokens divided by the reporting window. |
| Errors and rejected requests | Was traffic completing? | Compare recorded 429 and 5xx counts with ingress errors, cancellations and requests refused before logging. |
| Cache usage and reuse | Are the busiest GPUs full, and are repeated prefixes useful? | Inspect the highest per-engine usage and the share of queried prefix tokens reused. An idle cache has no hit rate. |

The [monitoring rules](../../deploy/k8s/monitoring.yaml) combine [vLLM metrics](https://docs.vllm.ai/en/v0.22.1/usage/metrics/) by cluster, namespace, workload and model. In Prometheus, query `{__name__=~"inferia_model:.*",namespace="inferia-models"}`. Compare the same time window and workload. Keep one scrape per engine for accurate totals. Optional [llm-d routing and LMCache](kubernetes.md) require separate commissioning. The example enables local prefix caching.

## Decide when to open access

The fleet profile allows one voluntary eviction at a time. Reapply the [orchestration Role](../../deploy/k8s/orchestration-role.yaml) before deploying this profile on an existing installation. Check the disruption budget after deployment. You can [practice a drain and an engine failure without GPUs](simulation.md#test-a-four-node-kubernetes-fleet).

- **Capacity.** Eight running or queued requests per copy is a starting target. At 80 requests the engine recommends ten replicas. The gateway can request more when p95 **completion** exceeds ten seconds with more than 20 samples in two minutes. The scaler takes the larger result, within 4–24. Scale-in uses a ten-minute stabilization window. The four minimum web pods each allow 64 in-flight requests for this deployment. Three healthy pods can admit 192 if requests are evenly distributed. Test with real connection reuse and uneven traffic.
- **Service targets.** The example dashboard targets 99.9% successful requests and first text within two seconds on 95% of measured streams. Set these after [measuring](tuning.md) the actual prompt lengths, output lengths and traffic mix. A customer agreement also needs a measurement window, exclusions, incident response and remedies. Monitor at the customer boundary.
- **Recovery.** Repeat the load test with a GPU host and then a web pod unavailable. Measure cold starts, lost streams and recovery. Test the [single controller restart](control-plane.md#3-migrate-and-deploy), database restore, credential revocation and rollback. Do not expose the site until the [acceptance checks](acceptance.md) pass.
- **Access.** Keep private applications on scoped keys. For employees, direct customers or distributors, [enable the optional hosted service](distribution.md#prepare-the-service) and test each channel separately. The fleet example starts private.
