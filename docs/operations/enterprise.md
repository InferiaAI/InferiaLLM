# Bring a site online

Start with one private model. Send a request, check the answer and verify who can use it. To practice without GPUs, [test the release](simulation.md#test-a-release).

**Kubernetes is optional.** Choose a setup by what you control, whether you own the hardware or rent it.

| What you have | How to connect it | Who adds capacity |
| --- | --- | --- |
| Linux servers where you control Docker and the GPUs | [Install a worker on each host](#dedicated-or-rented-servers) | Your team adds servers to the pool |
| A GPU cluster managed by Kubernetes | [Connect the cluster](#kubernetes-fleet) | Kubernetes places model copies. KEDA adjusts their count. Your cluster operator supplies the machines |
| A running model with a private API | [Register its endpoint](#existing-model-server) | The team running the model manages its hardware and scaling |

## 1. Prepare a private installation

Keep the platform running on your infrastructure. The **gateway** receives application requests. The **controller** manages deployments. You can close the dashboard after setup.

- For a single management host, [install with Docker Compose](containers.md). It starts the application, PostgreSQL and Redis. The GPU servers may be elsewhere.
- For multiple gateway copies, [install on Kubernetes](control-plane.md). If the same cluster will run models, follow the [fleet walkthrough](fleet.md) from the start. It includes the controller setup. The example uses one controller, so rehearse its recovery.

Give the site a stable private HTTPS address. In Compose, point the [private proxy](containers.md#publish-only-the-ports-you-need) at the web port (default 8000). Confirm an outside client cannot reach the dashboard, management API, controller, workers, databases or metrics. Restrict outbound traffic to approved destinations.

Assign owners for secrets, backups, alerts and incidents. Restore a backup into a separate database. Record the time needed, the last recoverable transaction and any outstanding credit holds. Review the [security checklist](security.md).

## 2. Set access and retention

Enroll an authenticator and rotate the initial password. Review **Administration → Roles** before inviting staff. The default local member can deploy models and issue keys. For [single sign-on](auth.md), assign roles through the identity provider and test account removal. Verify [permissions](../product/requirements.md#roles-and-access) in the console and API, including denied actions and isolation between two organizations.

New organizations record request metadata with prompt capture off. Check existing settings after an upgrade. Keep [IP reporting](security.md#inference-privacy) off unless approved. Decide how long to retain logs, audits and backups, who can read them and how to verify deletion.

## 3. Connect capacity once

A **pool** groups resources. GPUs remain unallocated until deployment. If a connection type is missing, check **Integrations → Compute providers** and the site’s [enabled adapters](../../src/orchestration/ADAPTERS.md).

### Dedicated or rented servers

1. Choose a trusted Linux server with Docker Compose, NVIDIA drivers and the NVIDIA Container Toolkit. The worker controls Docker on that host. [Install the matching worker and check its GPUs](../../apps/worker/README.md#connect-a-gpu-host) before enrolling. Move any existing traffic off the GPUs you intend to use.
2. Open **Compute pools → New pool → Self-hosted**. Group servers with matching hardware. For eight four-GPU servers, set **Max nodes** to `8` and **Maximum GPUs per model copy** to `4` if a copy can use a whole server. The pool shows **Awaiting worker**.
3. Open the pool and choose **Workers → Add worker**. If the platform shares this Docker host, select the same-host option. Select **Generate token**. Save the generated `.env` and `compose.yaml` together in a private directory on the GPU host. Give each host a unique `NODE_NAME`, its own files and a fresh single-use token.
4. On a separate host, set `CONTROL_PLANE_URL` to the private gateway address the worker can reach, such as `https://control.example.com/api`. Check [registration and WebSocket forwarding](../../apps/worker/README.md#connect-a-gpu-host). Set `WORKER_ADVERTISE_URL` to the worker’s stable private address that the gateway can reach. Restrict its port (default 8080) to the gateway. Protect traffic across networks with TLS. On a shared host, keep the generated internal addresses and check the Docker network.
5. In the directory with the two files, run

   ```sh
   chmod 600 .env
   docker compose config --quiet
   docker compose up -d
   docker compose logs --tail=60 worker
   ```

6. In **Workers**, confirm the host is connected and the GPU count matches your device check. Repeat on each host. A connected worker can receive assignments. Test model readiness in step 4.

**After logout** the worker keeps running. Enable Docker at boot and preserve the `worker-state` volume, node name and model containers. After a [restart](../../apps/worker/README.md#what-survives-a-restart), the worker confirms assignments with the controller and checks each model. An empty volume requires a fresh token.

### Kubernetes fleet

Follow the [NVIDIA](fleet.md) or [AMD Instinct](amd.md) guide. Choose eligible hosts, set a GPU budget for the model namespace and verify storage and monitoring. In **Compute pools → New pool → Kubernetes**, select the matching GPU resource and create the pool. **Configured** means the settings are saved. Kubernetes uses the cluster profile to place pods across eligible hosts. No per-host InferiaLLM worker is needed.

After deploying, check that the model copies are ready and the [autoscaler sees demand](kubernetes.md#4-verify-before-admitting-traffic). If your cloud adds machines automatically, check its separate limits and startup time. Extra model copies can wait for GPUs or storage.

### Existing model server

Use **Deployments → New deployment → Connect endpoint**. Choose the task, enter the server's API base URL (for example `https://model.internal.example/v1`), its exact model ID and a deployment name such as `support-chat`. Supply the server key over HTTPS if required. Approve only the intended private host in `UPSTREAM_ALLOWED_INTERNAL_HOSTS`. Choose **Register endpoint** and find it under **Compute pools → External endpoints**. For a predefined service that operators select from a pool, use the [managed endpoint plugin](../../src/orchestration/ADAPTERS.md#attach-a-model-service).

SSH gives you a shell. A temporary tunnel stops working when it closes. Use a stable address reachable from the gateway and keep the model service running independently. **Enabled** means the route accepts requests. The host stays outside the worker inventory. Disabling a route leaves admitted requests and the server running. Rental charges can continue.

## 4. Approve, deploy and verify a model

**For a pool**, follow these steps before testing.

1. In **Deployments → New deployment → Deploy a recipe**, select the pool and choose **Copy pool ID**.
2. Have the administrator [test the model](tuning.md) and [publish a recipe](recipes.md) with the release, engine, GPU allocation and settings for this pool. The default Compose catalog at `deploy/recipes/approved.json` starts empty.
3. Review the approved recipe, name the deployment `support-chat` and choose **Deploy**. Wait for **Running**. If no recipe appears, check the pool ID, provider, hardware and catalog.

**For every deployment**, including a registered endpoint, verify the complete request path.

1. Select the deployment in **Sandbox**. Try a known question and [check the answer](quality.md). Test each deployment separately before combining models in [Multi-model](multi-model.md).
2. Copy **Deployment ID** from the deployment overview. To restrict an application key to this deployment, use the [operator API](../../src/orchestration/API.md#deploy-and-verify). With `api_key:create`, send `name` and `deployment_id` to `POST /api/management/api-keys`. Save the one-time `secret_key` in a secret manager. Omitting the deployment ID creates a broader workspace key.
3. Use the address under **Application API**. Set `model` to the deployment name. Keep the model server private so callers cannot bypass gateway limits and accounting. For chat, supply the temporary key as `INFERIA_API_KEY` and run the [site check](site.md) from the repository root in an Inferia Python environment. Replace the example origin and name with yours.

   ```sh
   python -m scripts.smoke.site --origin https://control.example.com --model support-chat
   ```

4. Expect an anonymous request to be rejected and two authenticated requests to succeed, one ordinary and one streamed. Confirm both in **Usage**. Test that the key cannot reach another deployment. Revoke the test key and [check denial on every replica](auth.md). Before permanently deleting a deployment, export any request history you need. Deletion removes individual logs and preserves daily usage totals.

## 5. Agree on service targets

Measure a [representative workload](load-testing.md) on the actual hardware before [planning capacity](capacity.md). In **Overview**, select the model and compare traffic with the wait for the first token. In **Usage**, check output speed, total duration and errors. Include requests rejected before they reach the app in your customer-facing measurements.

- **Service objective (SLO)** sets a measurable target. For example, 95% of streams should deliver first text within two seconds at the agreed peak traffic. Define the measurement window, success rate and completion deadline.
- **Operating limits** cover warm and maximum model copies, memory per copy, queue length and what happens at capacity. Test a burst, loss of a GPU host, controller restart and database failover. Verify [maintenance](control-plane.md#5-drain-one-web-pod-for-maintenance) lets open streams finish while new requests reach healthy copies.
- **Service agreement (SLA)** records the customer commitment, exclusions, incident response and remedies. Use measured performance and recovery times. Keep [site evidence](verification.md) with the exact release, worker, engine and model versions.

## 6. Choose who can send requests

Private applications use deployment-scoped keys at `/inf/v1`. For the options below, [enable hosted inference](distribution.md#prepare-the-service) and sign in as the local superadmin. Expose only approved routes on a separate HTTPS origin. The portal opens at `/api/hosted/` and hosted keys use `/api/hosted/v1`.

| Audience | Operator action |
| --- | --- |
| Employees with individual accounts | In **Distribution → Access**, choose **Invitation only**, save access, import approved emails and deliver the single-use codes privately. Review existing accounts because changing registration leaves them active |
| Public customers | Choose **Anyone** after [testing registration and the first charge](distribution.md#verify-the-first-customer-charge). Credits are manual. Arrange payment collection, recovery, abuse prevention and support |
| Distribution partners | In **Distribution → Distributors**, select the approved models, issue a key per partner and fund each account. Verify pricing, listings, limits, interrupted streams and the monthly statement. [OpenRouter onboarding](distribution.md#openrouter-handoff) requires partner approval |

Use the [site acceptance checklist](acceptance.md) before opening access. Start with limited traffic. If errors or unsettled requests rise, pause new admissions, preserve transaction IDs and follow the [rollback procedure](platform.md#upgrade-and-rollback). Compare balances and usage before reopening.
