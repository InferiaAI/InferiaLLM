# How InferiaLLM works

A data center can serve `support-chat` on four GPUs in the morning and 24 at peak demand. Applications keep the same API key, URL and model name as the number of copies changes.

Read from the top to follow a request. The dashed arrows show how operators manage the models separately. Closing the dashboard leaves the gateway running.

![The gateway checks access, limits traffic, routes to a worker, Kubernetes or an existing endpoint and streams the answer. Private controls manage deployments.](inference.svg)

The [32-GPU example](operations/fleet.md) illustrates a scaling policy. With 80 active or waiting requests and a target of eight per copy, the cluster asks for ten copies. At one GPU each, that leaves 14 more within the quota and eight outside it.

## What runs where?

| Component | Where it runs | What it does |
| --- | --- | --- |
| Dashboard and operator API | Private web service | Administrators connect capacity, approve access and monitor deployments. |
| Deployment controller | Separate process at your site | Checks deployment settings, contacts workers or Kubernetes and records the endpoint and state. |
| Inference gateway | Part of the web service | Checks credentials and limits, routes requests to the model, streams responses and records usage. |
| Model server | Your GPU hosts or a service you connect | Loads model weights, runs inference and holds the model's working memory. |
| PostgreSQL and Redis | Private services at your site | PostgreSQL keeps durable configuration and usage. Redis holds short-lived counters. |
| [Customer portal and billing](operations/distribution.md) | Optional extension of the web service | Manages customer keys, model offers, prepaid balances and distributor access. |

A [single-host installation](operations/containers.md) runs the web service and controller in the app container alongside separate PostgreSQL and Redis containers. The [Kubernetes layout](operations/control-plane.md) scales the web service separately and runs one active controller. Both can manage compute on other machines.

## How a model goes live

1. **Connect capacity.** Choose one of the paths below. A pool records which resources belong together. An empty pool holds no GPU reservation.
2. **Approve a recipe.** The site operator fixes the pool, model revision, serving software and GPU count per copy in a [catalog](operations/recipes.md). A model operator chooses the approved entry and a deployment name.
3. **Start the model.** A worker runs the container, or Kubernetes schedules the workload. For a model already running elsewhere, register the endpoint and skip the model launch.
4. **Confirm it can serve.** Check readiness, send a real request through the gateway and compare the answer with a known result. A connected worker alone says nothing about model readiness.

| Your starting point | What stays running | What you manage |
| --- | --- | --- |
| [Owned or rented Linux servers](operations/enterprise.md#dedicated-or-rented-servers) | A worker on each server reconnects to the control plane. The gateway must also be able to reach its private inference address. | Host availability, GPUs, Docker, drivers, networking and worker credentials. Kubernetes is optional. |
| [Kubernetes fleet](operations/enterprise.md#kubernetes-fleet) | The controller creates a private Service and a workload for each deployment. Kubernetes maintains the requested model copies. | Device support, eligible hosts, storage, network policies, GPU quotas and scaling limits. |
| [Existing model service](operations/enterprise.md#existing-model-server) | The gateway uses a stable, approved address. The upstream operator runs the model and its replicas. | Upstream availability, credentials, allowed hosts and the serving contract. |

**Closing the browser is safe.** Keep the platform and the selected serving path online. A laptop SSH tunnel disappears when the session ends. It cannot provide a persistent model address. A gateway can continue to call an existing healthy endpoint during a controller restart, but new deployments and worker reconciliation need the controller. [Test that recovery at your site](operations/acceptance.md).

## How a request reaches a GPU

1. A private app presents a deployment key at `/inf/v1`. A [customer or distributor](operations/distribution.md) uses its own key and a published model name at `/api/hosted/v1`. For paid requests the hosted service checks the offer and reserves credit.
2. The gateway checks access and available request slots. A bounded queue absorbs short bursts. A full queue can reject requests before they reach a GPU. [Set admission limits](operations/gateway-routing.md#bound-concurrency-and-monitor-overload) for the number of web processes you run.
3. The gateway selects the worker, cluster service or registered endpoint. The model server generates the answer. The controller and dashboard stay outside the token stream.
4. The gateway returns the response, records usage and reports timing. For hosted requests, the [ledger](operations/distribution.md#metering-and-recovery) settles the charge. Reconcile unresolved reservations before invoicing.

## Where caching helps

Suppose a support application sends the same manual with every question. A **KV cache** stores intermediate calculations from those tokens. A model copy that still has the manual in memory can reuse that work. This is separate from storing downloaded model weights or replaying an answer.

| Goal | How it works | How to enable it |
| --- | --- | --- |
| Reuse the beginning of a prompt | vLLM reuses matching input on the same copy. | Already enabled in the [sample fleet recipe](../deploy/k8s/fleet/recipe.json). |
| Send similar prompts to the same worker | Inferia predicts likely reuse from matching initial text and avoids overloaded copies. | Opt in to [worker prefix routing](operations/gateway-routing.md#enable-prefix-affinity) for replicated vLLM chat. |
| Select a Kubernetes pod by reported cache contents | A separate llm-d router uses events from model servers to locate cached input. Normal Kubernetes Services balance connections. | Install the router, restrict event access, enable [KV events](operations/kubernetes.md#publish-cache-events-for-an-llm-d-router) and send traffic through the router endpoint. |
| Keep more calculations in memory | LMCache moves cached data into host RAM local to each pod. | Supply a compatible image and a [memory budget](operations/gateway-routing.md#choose-a-kubernetes-cache-option). The profile accepts LMCache or llm-d events, one at a time. |

An existing OpenAI-compatible router, including an independently operated AIBrix installation, can also sit behind a [connected endpoint](operations/gateway-routing.md#connect-a-router-or-existing-endpoint). The upstream router owns the final server choice.

## What happens when traffic grows?

The example keeps four copies warm and caps the deployment at 24. Available GPUs, storage and startup time determine when new copies can actually respond. Increasing the model count never rents more servers by itself.

The cluster example uses three projects that have reached the Cloud Native Computing Foundation’s graduated level. [Prometheus](https://www.cncf.io/projects/prometheus/) collects load and timing measurements. [KEDA](https://www.cncf.io/projects/keda/) uses those signals to adjust the desired copy count. [Kubernetes](https://www.cncf.io/projects/kubernetes/) places the copies on eligible hosts. An optional [Envoy](https://www.cncf.io/projects/envoy/) proxy can balance worker traffic. Install only the components required by your [routing choice](operations/gateway-routing.md#choose-a-route).

Compare the wait for first text, output tokens per second, queue depth and failures for each model. Repeat the [load test](operations/load-testing.md) with a host unavailable. Set [service targets](operations/enterprise.md#5-agree-on-service-targets) using those measurements.

## Where to find the code

| Responsibility | Source |
| --- | --- |
| User interface and worker | [Dashboard](../apps/dashboard) · [GPU worker](../apps/worker) |
| Access and requests | [Identity and permissions](../src/api_gateway) · [Inference gateway](../src/inference) |
| Deployment | [Orchestration](../src/orchestration) · [Compute adapters](../src/providers) · [Plugins](../plugins) |
| Installation and checks | [Deployment files](../deploy) · [Database schema](../src/infra/schema) · [Site checks](../scripts/smoke) · [Regression tests](../src/tests) |
