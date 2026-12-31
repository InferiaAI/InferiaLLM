# Bring a site online

Follow the [site acceptance checklist](acceptance.md) and run the [private site probe](site.md) before offering access. Start with a private installation and one model. Give each step an owner. Keep the resulting checks with the release, including the exact worker, model and engine versions.

| Step | Owner | Ready when |
| --- | --- | --- |
| Prepare the site | Infrastructure administrator | Only intended private routes are reachable and a backup has been restored |
| Set access | Organization administrator | Two separate organizations can each see and use only their own resources |
| Connect capacity | Infrastructure administrator | Available hardware and model names match the site inventory |
| Run a model | Model operator | A normal request and a streamed request both produce the expected result |
| Set limits | Reliability lead | Measured throughput, recovery and response time meet the agreed targets under peak load |
| Open access | Service owner | Usage, access revocation, and any credit movements reconcile for each channel |

## 1. Prepare a private installation

Use the [local preview](simulation.md#interactive-preview) for a walkthrough. Use [Compose](containers.md) for a private single host or [Kubernetes](control-plane.md) for independently scaled web replicas with a managed model service. The Kubernetes example still has one controller. Establish and rehearse its recovery time before promising availability.

Keep the console and management API on a private origin. The web process listens on port 8000 by default. Keep the controller (8080 and 50051), workers, PostgreSQL, Redis and metrics on private networks. Terminate HTTPS at the gateway, protect traffic between services and restrict outbound connections to approved model services. Set the public and private hostnames before enrolling workers. Test the blocked routes from outside the operator network.

Assign owners for secrets, backups, alerts and incident response. Store the initial credentials privately. Verify a restore into a separate database and record elapsed time, outstanding credit holds and the last recoverable transaction. Check [the security controls](security.md) before onboarding real users.

## 2. Set access and retention

Sign in, enroll an authenticator and rotate the initial password. If your organization uses [single sign-on](auth.md), verify both a valid login and removal of an account. For local identity, review **Users**, **Roles** and **Organization** under **Administration**. For SSO, assign access through your identity provider. Grant only the permissions needed for each [responsibility](../product/requirements.md#roles-and-access). Test a denied action through the API as well as in the console.

New organizations record request metadata without prompt capture by default. Review the setting on existing organizations after an upgrade. Keep [IP reporting](security.md#inference-privacy) off unless approved. Set a retention period for logs, audit events and backups. Record who can access them and how deletion is verified.

## 3. Connect capacity once

Choose the connection closest to the equipment. Only install the integrations the site will use. Keep provider credentials in the site's secret store.

| Available capacity | Connection | Verification |
| --- | --- | --- |
| Dedicated Linux servers with Docker and GPU access | Open **Compute pools → New pool** and choose **Self-hosted**. Open **Workers → Add worker** and follow the [host setup](../../apps/worker/README.md#connect-a-gpu-host) on each server. | Wait for a connected worker. Compare the reported devices and memory to the physical inventory. |
| A running model server, including one in a rented container | Choose **Deployments → New deployment → Connect endpoint**. Supply the model ID and a private address the gateway can reach. | Open **Compute pools → External endpoints** and select the model. Send a test prompt in **Sandbox**. |
| An approved model service that operators can select as a pool | Install the [managed endpoint plugin](../../src/orchestration/ADAPTERS.md#attach-a-model-service). Set its organization, model and approved address. | Confirm the model is listed, then check that a different organization cannot attach it. |
| A separate Kubernetes serving cluster | Follow the [vLLM deployment guide](kubernetes.md). Assign a namespace, limits, storage and one scaling controller per workload. | Load the model, check placement, remove one replica and measure recovery. |

The server decides which connections appear under **Integrations → Compute providers**. A provider name alone does not provision a cloud account. Use a [separate adapter package](../../src/orchestration/ADAPTERS.md) when a new site needs custom lifecycle operations.

### Why can a model answer questions when there are no pools?

SSH gives an operator access to a machine. Connecting its model endpoint lets InferiaLLM send requests. Neither step registers the machine for new deployments. **Enabled** means the route accepts requests. Test the model to confirm it responds. Disabling the route leaves the server running and rental charges may continue.

Use the address under **Application API** with a workspace key. For chat this is `/inf/v1/chat/completions`. [Customer portal](distribution.md) keys use `/api/hosted/v1/chat/completions`. Both paths send requests to the configured model server. Keep that server on a private network. Anyone with direct access to it can bypass InferiaLLM's limits and accounting. A loopback address such as `127.0.0.1` is local to the process making the connection.

For an external endpoint, the gateway rechecks the route and key when admitting new requests. Concurrent requests can share an ongoing check. Disabling a route leaves already admitted requests in progress. Upgrade every gateway process before relying on this behavior. [Worker pools](gateway-routing.md) have separate routing and cache settings.

To let InferiaLLM place models on a host, use a dedicated machine where you control Docker. The worker must reach the control plane and the gateway must reach the worker. A pool shows **Awaiting worker** until registration. Before enrolling a server that already runs a model, move its traffic and free the GPU to prevent competing allocations.

## 4. Approve, deploy and verify a model

1. The infrastructure administrator [tests the configuration](tuning.md) and publishes an [approved recipe](recipes.md) for the pool UUID. It specifies the source, model revision, engine, GPU allocation and applicable runtime settings. Compose mounts `deploy/recipes/approved.json` at `/etc/inferia/recipes/approved.json`. The initial list is empty.
2. The model operator opens **Deployments → New deployment → Deploy a recipe**, chooses a compute pool, reviews an approved recipe, names the deployment and selects **Deploy**. If no recipe appears, use **Copy pool ID** and ask the administrator to check the catalog. If a recipe changes, review the new version before deploying.
3. When the deployment reaches **Running**, select it in **Sandbox**. Send a known question and check the answer. The simulator echoes the question. With a real engine, compare the output to your quality checks.

For a compatible upstream with independent access credentials, use **Connect endpoint** and verify the URL, upstream model ID and permitted network path. To compare two responses, review a draft or test voice input and output, use [Multi-model](multi-model.md) after each deployment works independently.

Create a separate **API key** scoped to that deployment. Run the [request example](../../README.md#send-a-request). Check **Overview** and **Usage**. Verify the key is refused on a different deployment, then revoke it and confirm removal after the configured authorization cache interval.

## 5. Agree on service targets

Use the [capacity worksheet](capacity.md) and [load test plan](load-testing.md) for the actual model, prompt sizes, output lengths and simultaneous streams. Write down the following before accepting traffic.

- How many requests must succeed per rolling month, which errors count and how long customers may wait for the first text and completed response.
- Minimum warm replicas, peak replicas, memory per replica, maximum queue length, time to add capacity and the action taken when the site is full.
- Who receives alerts, how long they have to respond and which customer remedies apply if an agreed service level is missed.

Monitor the [gateway](gateway-routing.md) and [serving cluster](kubernetes.md#5-tune-service-objectives) together. Test a traffic burst, one unavailable server, controller restart and database failover. Ensure an open stream finishes during [maintenance](control-plane.md) and new work goes to a healthy replica. Measure the actual recovery time. Retain results separately from the [simulator results](verification.md).

## 6. Choose who can send requests

- **Private applications** receive a scoped key and the private base URL ending in `/inf/v1`.
- **Customers** use the optional [signup portal](distribution.md#customer-access). Publish only its approved routes on a separate origin. Test a zero balance, one verified credit, a replay of the same credit, key replacement and a billed stream. Credits are manual. Arrange payment collection, account recovery, abuse prevention and support before public signup.
- **Distributors** receive an independent [account and funded key](distribution.md#operator-grants-and-distributors). Check approved models, prices, identifiers and interrupted streams with each partner. A working endpoint alone does not list a service on an external marketplace.

Start with limited traffic. If error rates or unsettled requests increase, pause new admissions, preserve transaction IDs and follow the [rollback procedure](platform.md#upgrade-and-rollback). Compare balances and usage before reopening.
