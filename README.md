<p align="center">
  <img src="./apps/dashboard/public/logo.svg" width="246" alt="InferiaLLM">
</p>

**InferiaLLM helps data centers, GPU clouds and enterprises turn their GPUs into an inference service.** Deploy models on hardware you own or rent, or connect a model you already run. Give your team a private API, sell access through a customer portal or supply a distributor such as OpenRouter.

<p align="center">
  <a href="./docs/operations/simulation.md#interactive-preview">Try without GPUs</a> &nbsp;·&nbsp;
  <a href="./docs/architecture.md">Architecture</a> &nbsp;·&nbsp;
  <a href="./docs/README.md">Operator guides</a> &nbsp;·&nbsp;
  <a href="https://github.com/InferiaAI/InferiaLLM/releases/latest">Downloads</a>
</p>

## How it works

![An operator uses the controller to deploy a model on workers or Kubernetes. Applications reach ready models through the inference gateway. An existing model endpoint can also serve requests.](docs/inference.svg)

**Deploy once.** Group compatible GPUs into a pool. Approve a [recipe](docs/operations/recipes.md) that fixes the model version, engine settings and GPUs per copy. The controller starts the model and checks readiness. An empty pool reserves no GPUs.

**Serve requests.** The built-in [inference gateway](docs/operations/gateway-routing.md) checks keys and limits, routes each request, streams the answer and records usage. The dashboard can close while the service keeps running.

## Choose a deployment

| What you have | How to connect it | Who handles growth |
| --- | --- | --- |
| Dedicated or rented Linux servers | [Run a worker on each host](apps/worker/README.md). Kubernetes is optional. | You add hosts. Inferia places model copies on registered capacity. |
| A Kubernetes cluster | [Select NVIDIA](docs/operations/fleet.md) or [AMD Instinct](docs/operations/amd.md) nodes and set a GPU budget. | Kubernetes places copies. KEDA can scale them with demand. Your cluster operator supplies hosts. |
| A model that already has an API | [Connect the private endpoint](docs/operations/enterprise.md#3-connect-capacity-once). | The existing service manages its GPUs and replicas. |

**Example fleet.** On [eight servers with four GPUs each](docs/operations/fleet.md), run Qwen3 8B with four copies ready, grow to 24 and leave eight GPUs outside the service budget. For a single server, see [Qwen4 on one H200](docs/operations/qwen4.md).

### Can requests reuse previous work?

The sample vLLM recipe reuses calculations for repeated text on each model copy. With several copies, choose a [routing and cache option](docs/operations/gateway-routing.md) for your workload.

- **GPU workers** can [send similar prompts to the same copy](docs/operations/gateway-routing.md#enable-prefix-affinity) while accounting for load.
- **Kubernetes** normally balances connections. For routing based on actual KV cache contents, [connect an llm-d router and enable cache events](docs/operations/kubernetes.md#publish-cache-events-for-an-llm-d-router).
- **LMCache** can keep more reusable work in host memory. [Choose it separately](docs/operations/gateway-routing.md#choose-a-kubernetes-cache-option). The current Kubernetes profile supports either LMCache offload or llm-d cache events.

## Quick start

For a local installation on Linux, use Git, Docker Compose v2, BuildKit, Python 3 and curl. For servers on other hosts, [configure a private HTTPS address](docs/operations/enterprise.md#1-prepare-a-private-installation) in place of localhost.

```sh
git clone --depth 1 --branch v0.2.0 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
./setup.sh --yes --build --public-url http://localhost:8000
curl --fail http://localhost:8000/readyz
```

Open the [dashboard](http://localhost:8000) on that host. Sign in with `SUPERADMIN_EMAIL` and `SUPERADMIN_PASSWORD` from the private `.env` file and change the initial password. This check confirms the platform is ready. [Connect compute and deploy a model](docs/operations/enterprise.md#3-connect-capacity-once) before sending traffic.

### Send a request

Try the deployment in **Sandbox**. [Create a key for that deployment](docs/operations/enterprise.md#4-approve-deploy-and-verify-a-model), set `INFERIA_API_KEY` privately and replace `support-chat` with the deployment name.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"support-chat","stream":true,
       "messages":[{"role":"user","content":"What is a GPU?"}]}'
```

## Go live

1. [Check model support](docs/operations/model-support.md) for chat, speech, images, video, OCR and search. [Test answers](docs/operations/quality.md) against examples from your customers.
2. [Measure capacity](docs/operations/load-testing.md#find-a-rate-for-the-capacity-planner) and [test failure recovery](docs/operations/acceptance.md). In **Overview**, select a model to see first-token time, output speed and traffic.
3. Keep administration private. [Enable customer or employee signup](docs/operations/distribution.md#customer-access) at `/api/hosted/` or [give a distributor access](docs/operations/distribution.md#openrouter-handoff) to selected models.

[Apache 2.0](LICENSE) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Upgrades](docs/operations/platform.md#upgrade-and-rollback)
