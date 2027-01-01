# First data center visit

Start on a private network with one noncritical host. Keep the existing service available for rollback. Assign an operator who can stop the rollout. Record the time, site, build revision, model, evidence and decision for each step. Never attach tokens, user prompts or raw customer logs to the record.

## Decide before the visit

| Site owner provides | Operator prepares |
| --- | --- |
| A dedicated Linux GPU host, supported driver and container runtime, device inventory and storage for weights | Controller and worker from the same revision, engine image and model license, exact model revision, local image cache or approved outbound access |
| Private names and routes between the gateway and workers, TLS, secret storage and restricted operator access | [Network and port settings](containers.md), private database and Redis, an authenticator and tested recovery credentials |
| A typical request mix, peak request rate, latency targets, allowed error rate and failure reserve | A tested [recipe](recipes.md), load generator, [capacity worksheet](capacity.md), rollback plan and named incident contact |

A local preview demonstrates the controls with synthetic traffic. It must stay isolated from production hosts, keys, customer data and payment systems.

## Go or stop

Steps 2–4 cover standalone workers. For Kubernetes use the [NVIDIA](fleet.md) or [AMD](amd.md) fleet checks in their place. Verify actual pod readiness, device counts and a private request before continuing.

| Gate | Check | Stop if |
| --- | --- | --- |
| 1. Installation | Follow [enterprise setup](enterprise.md). Use a private site hostname during installation. Verify database restore, operator login, revocation and tenant isolation. | A public network can access the console, internal services, metrics or admin paths. A restore or access check fails. |
| 2. Inventory | For standalone NVIDIA hosts, run `nvidia-smi -L`, `docker info` and `docker compose version`. Check the exact device count and available memory. Confirm no other workloads claim these devices. | Any required device is missing, unhealthy, already in use or mismatched. |
| 3. Connection | In **Compute pools → New pool**, choose **Self-hosted**. Group identical servers. Set the maximum GPUs for one model copy on a single host and the maximum number of servers. Click **Create pool**. It should say **Awaiting worker**. | The pool, site address, organization or limits are wrong. Creating this record alone assigns no devices. |
| 4. Worker | In **Workers → Add worker**, use a new token per host. Follow the [worker guide](../../apps/worker/README.md#connect-a-gpu-host). Check the two addresses from opposite sides. Confirm a live connection, ready host, updated heartbeat and the correct GPU count. | The worker shows as disconnected, lacks GPUs or reports stale data. Check the logs, driver, runtime, TLS and firewall before issuing another token. |
| 5. Serving | Approve a recipe for that exact pool. Deploy privately. Wait for readiness, [check answers](quality.md), run the [site probe](site.md) and check Usage. Compare with a direct engine request. | Loading fails, the revision differs, a required answer changes, a stream stops early, usage is missing, or anonymous access succeeds. |
| 6. Performance | [Check a private chat deployment](load-testing.md#check-a-private-chat-deployment). Measure cold start, a sustained representative peak, bursts, mixed customers and long output. Lose a host in staging, exercise a rolling drain, restart the controller and test database failover. Measure recovery time. | Capacity falls below the agreed reserve, queues keep growing, errors or latency exceed targets, an in-flight request is lost or monitoring fails. |
| 7. Distribution | Only after private acceptance, configure [distribution](distribution.md). Verify signup policy, each partner’s model selection, an account at its limit and one exact balance match. | An unauthorized request succeeds or incurs a charge. Payment, privacy, support, key rotation or incident procedures are missing. |

Open a limited share of traffic only after the required gates pass. Check errors, latency, queue depth, open streams and unsettled charges between increases. If a gate fails, stop increasing traffic. Route new requests to the last known healthy deployment, [drain connections](control-plane.md#5-drain-one-web-pod-for-maintenance) and [roll back](platform.md#upgrade-and-rollback). Preserve volumes and credit records. Do not delete a pool to roll back a model.

## What the numbers mean

**Service objective (SLO).** Under **Usage**, select a deployment and time range with all outcomes. The default site targets are 99.9% successful logged requests and 95% of measured streams reaching their first token within 2 seconds. Change `INFERIA_TARGET_SUCCESS_PCT`, `INFERIA_TARGET_FIRST_TOKEN_PCT` and `INFERIA_TARGET_FIRST_TOKEN_MS` in the web service environment, then roll out the same values on all replicas. These reporting settings are applied to the selected history. Align alert rules separately. They do not allocate capacity.

**Scaling.** Worker enrollment adds a server. The [Kubernetes serving profile](kubernetes.md#3-turn-on-queue-aware-autoscaling) bounds automatic model copies and uses queue and latency measurements. Only available devices can serve them. The cluster owner manages machine capacity. An external service controls its own scaling. Web replica scaling protects the gateway separately.

**Service agreement (SLA).** Agree with the customer on the window, response deadlines, remedies and which failures count. At 99.9% success, one million eligible requests allow 1,000 failures. Count customer-visible overload, timeouts and interrupted streams at the client boundary. An installation without traffic has no measured availability.
