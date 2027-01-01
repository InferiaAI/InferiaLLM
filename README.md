<h1><img src="https://raw.githubusercontent.com/InferiaAI/InferiaLLM/main/apps/dashboard/public/logo.svg" width="276" alt="InferiaLLM"></h1>

**Run an inference service on your own GPU fleet.** InferiaLLM gives data centers, GPU clouds and enterprises one place to connect servers, deploy models and control who can use them. Serve internal applications, sell access directly or supply a router from the same installation.

[Deploy a 32-GPU fleet](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/fleet.md) · [Try without GPUs](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/simulation.md#interactive-preview) · [Architecture](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/architecture.md) · [Operator guides](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/README.md) · [Releases](https://github.com/InferiaAI/InferiaLLM/releases)

![GPU servers connect to InferiaLLM for deployment, routing and usage tracking. Private applications, direct customers and routers get separate access.](https://raw.githubusercontent.com/InferiaAI/InferiaLLM/main/docs/inference.svg)

## From eight servers to one API

Suppose a data center has **eight servers with four GPUs each**. It wants to run a chat service during the day and keep capacity available for maintenance. Applications send requests to `support-chat` regardless of which server answers.

| Decision | Example configuration | What the operator sees |
| --- | --- | --- |
| Connect capacity | Label eight Kubernetes hosts and give the serving namespace a 24-GPU budget | 32 GPUs installed, at most 24 assigned to this service |
| Approve a model | Pin Qwen3 8B to a specific release and use one GPU per copy | A reviewed recipe with memory, context and batching limits |
| Follow demand | Keep four copies warm, allow up to 24 and wait ten minutes before scaling down | With 80 running or waiting requests and a target of eight per copy, the demand signal calls for ten copies |
| Check service quality | Compare request volume, first-token time and output speed by model | See when queues grow, streams slow down or the service starts refusing requests |
| Take a server offline | Drain one four-GPU host and repeat the load test | 28 GPUs remain. Check actual placement, startup time and interrupted streams before accepting the result |

[Run this example](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/fleet.md) with the [cluster profile](https://github.com/InferiaAI/InferiaLLM/blob/main/deploy/k8s/fleet/profile.yaml), [quota](https://github.com/InferiaAI/InferiaLLM/blob/main/deploy/k8s/fleet/quota.yaml) and [model recipe](https://github.com/InferiaAI/InferiaLLM/blob/main/deploy/k8s/fleet/recipe.json). These are planning inputs. Measure the sustainable request rate on your hardware before promising capacity.

## Quick start

For a private installation on Linux, use Git, Docker Compose v2, BuildKit, Python 3 and curl. The following starts the dashboard, gateway, controller, PostgreSQL and Redis. It allocates no GPUs.

```sh
git clone --depth 1 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
./setup.sh --yes --build --public-url http://localhost:8000
curl --fail http://localhost:8000/readyz
```

Open [the dashboard](http://localhost:8000) on that host. Sign in with the credentials printed by setup, connect your authenticator and rotate the initial password. Keep `.env` private. For a customer installation, check out a reviewed [release](https://github.com/InferiaAI/InferiaLLM/releases) before setup and configure [private access and HTTPS](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/containers.md).

### Connect compute

| What you have | First action | Who runs the model |
| --- | --- | --- |
| Dedicated or leased GPU servers | Create a **Self-hosted** pool in **Compute pools**. Open **Workers → Add worker** and [install the worker](https://github.com/InferiaAI/InferiaLLM/blob/main/apps/worker/README.md) on each host. Verify its last check-in and GPU count. | The worker starts and monitors model containers on the host. |
| A GPU cluster | [Connect a Kubernetes namespace](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/kubernetes.md), select eligible nodes and set a shared quota. | Kubernetes places the copies. The cluster operator manages the underlying nodes. |
| A running model server | Open **Deployments → New deployment → Connect endpoint**. Enter a reachable address, upstream model ID and credentials. | The server owner manages GPUs and scaling. The endpoint appears in Deployments. |

A new pool starts empty. An SSH session only gives you a shell. Install the worker as a persistent service or use a cluster so serving can continue after you sign out. [See how the pieces connect](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/enterprise.md#3-connect-capacity-once).

### Deploy a recipe

An administrator [approves a model release and settings](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/recipes.md) for a specific pool. In **Deployments → New deployment → Deploy a recipe**, select the pool, review the recipe and name the deployment `support-chat`. Once it is running, select it in **Sandbox** and send a known prompt.

| Another starting point | What you can verify |
| --- | --- |
| [Qwen4 on an H200](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/qwen4.md) | Start a private model server with pinned weights, connect it and stream a response. |
| [Multiple models](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/multi-model.md) | Compare deployments or combine speech recognition, reasoning and speech generation. |
| [Local simulator](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/simulation.md#interactive-preview) | Test sign-in, requests, customer credit and distributor access without downloading weights. |

## Send a request

Use [a key scoped to the deployment](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/distribution.md#prepare-the-service). Store it as `INFERIA_API_KEY` in your shell. Replace `support-chat` with your deployment name.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"support-chat","stream":true,"max_tokens":128,
       "messages":[{"role":"user","content":"What is a GPU? Answer in one sentence."}]}'
```

Expect streamed text followed by `[DONE]`. In **Overview**, select the model and compare traffic with the wait for first text. **Usage** separates output speed from total duration. [Read the metrics](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/fleet.md#read-the-service-signals).

## Choose who gets access

Keep administration private. Enable the [hosted plugin](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/distribution.md#prepare-the-service) only if you need separate customer or distributor accounts. Publish the allowed customer routes on your own HTTPS domain.

| Audience | How access works | API base path |
| --- | --- | --- |
| Internal applications | [Organization roles](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/auth.md) and deployment keys | `/inf/v1` |
| Employees or selected customers | In **Distribution → Access**, choose **Invitation only**. Import emails and send each person their sign-up code. | `/api/hosted/v1` |
| Direct customers | Set model prices, choose **Anyone** and share `/api/hosted/`. Customers sign up and save a key. Grant credit before use. | `/api/hosted/v1` |
| Routers and resellers | Issue a separate distributor key and share the approved model IDs and limits. [Complete partner onboarding](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/distribution.md) with the router. | `/api/hosted/v1` |

Use **Distribution → Traffic & charges** to reconcile usage and charges by channel. Payments and partner settlement happen outside InferiaLLM.

## Operate a site

- **Size the fleet.** [Benchmark a replica](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/tuning.md) with real prompts and output lengths. Use **Internal → Capacity planner** to include spare hosts and [gateway limits](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/capacity.md).
- **Protect live traffic.** [Scale the web tier](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/control-plane.md), monitor queues and [test a failure and a restore](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/acceptance.md) before opening access.
- **Keep versions together.** This repository builds the dashboard, gateway, controller, Go worker and optional plugins. Check `docker compose exec app inferiallm --version` and follow the [upgrade and rollback guide](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/platform.md#upgrade-and-rollback).

[Apache 2.0](https://github.com/InferiaAI/InferiaLLM/blob/main/LICENSE) · [OSI approved](https://opensource.org/license/apache-2.0) · [Security](https://github.com/InferiaAI/InferiaLLM/blob/main/SECURITY.md) · [Contributing](https://github.com/InferiaAI/InferiaLLM/blob/main/CONTRIBUTING.md) · [Release checks](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/verification.md)

Model weights have separate licenses. Review the terms for every model you serve.
