<p align="center">
  <img src="./apps/dashboard/public/logo.svg" width="246" alt="InferiaLLM">
</p>

**InferiaLLM turns GPUs you own or rent into an inference service.** Data centers can sell spare capacity through a customer portal or a distribution partner. Startups can run models behind one OpenAI-compatible API and add capacity without changing their application.

<p align="center">
  <a href="./docs/operations/simulation.md#test-a-release">Try without GPUs</a> &nbsp;·&nbsp;
  <a href="./docs/architecture.md">Architecture</a> &nbsp;·&nbsp;
  <a href="./docs/README.md">Operator guides</a> &nbsp;·&nbsp;
  <a href="https://github.com/InferiaAI/InferiaLLM/releases/latest">Downloads</a>
</p>

## How it works

An app asks for `support-chat`. InferiaLLM checks the key, sends the request to the model and streams the answer back. The app keeps the same URL and model name as you add GPUs.

[![The gateway checks access, limits traffic, routes to a model and streams the reply. Operators manage deployments separately. In the 32-GPU example, 80 active or waiting requests call for 10 model copies.](docs/inference.svg)](docs/architecture.md)

**Where the request goes** depends on your setup. On [Linux workers](docs/operations/gateway-routing.md#enable-prefix-affinity), the gateway can send similar prompts to the same copy unless it gets too busy. On [Kubernetes](docs/operations/fleet.md), KEDA can add copies as the queue grows. For repeated prompts, choose [llm-d to find cached input or LMCache to keep more of it in server memory](docs/operations/gateway-routing.md#choose-a-kubernetes-cache-option). Both are optional.

[Follow one request](docs/architecture.md) · [Configure the gateway](docs/operations/gateway-routing.md) · [Set service targets](docs/operations/enterprise.md#5-agree-on-service-targets)

## Choose a starting point

| You have | What you can do |
| --- | --- |
| **A data center with spare GPUs** | [Run Qwen3 8B on eight servers](docs/operations/fleet.md). Keep four copies ready and scale up to 24. [Publish prices and track usage](docs/operations/distribution.md) by customer or distributor with the hosted extension. |
| **A startup renting a server** | [Install a worker](apps/worker/README.md) and [deploy a tested recipe](docs/operations/recipes.md). Give each app a key and measure time to first token before renting more capacity. [See a one-GPU Qwen4 setup](docs/operations/qwen4.md). |
| **A model running in your company** | [Connect the existing endpoint](docs/operations/enterprise.md#existing-model-server). Keep access private or [invite employees by email](docs/operations/distribution.md#customer-access). |

### What we tested

[Four simulated GPU workers](docs/operations/simulation.md#reference-results) ran on one host at **80 requests per second**. Model copies scaled from **2 → 4 → 2**. These tests measure routing and recovery. [Size your GPUs](docs/operations/load-testing.md) with your own models.

| Test | Observed result |
| --- | --- |
| Planned maintenance | **12,000 of 12,000** requests completed as a worker drained. |
| Sudden process failure | **14,398 of 14,400** completed. The simulator was ready again in **14.2 seconds**. |
| Repeated prompts through llm-d | Median time to first text fell from **57.60 ms to 25.02 ms** in a separate cache test. |

## Quick start

Use a Linux x86-64 host with Git, Python 3, curl, Docker Buildx and Compose 2.24.4 or newer. This installs the core locally. For remote GPU hosts, [configure a private HTTPS address](docs/operations/enterprise.md#1-prepare-a-private-installation) before enrolling workers.

```sh
git clone --depth 1 --branch v0.2.2 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
image=ghcr.io/inferiaai/inferiallm
digest=$(docker buildx imagetools inspect "$image:0.2.2" --format '{{.Manifest.Digest}}')
./setup.sh --yes --public-url http://localhost:8000 --image "$image@$digest" \
  --worker-image ghcr.io/inferiaai/inferiallm-worker --worker-image-tag 0.2.2
curl -fsS http://127.0.0.1:8000/readyz
```

Open the [dashboard](http://localhost:8000/dashboard). Sign in with `SUPERADMIN_EMAIL` and `SUPERADMIN_PASSWORD` from the private `.env` file, enroll your authenticator and change the password under **Security**. [Connect compute and deploy a model](docs/operations/enterprise.md#3-connect-capacity-once).

For the customer portal, Kubernetes or provider plugins, [build with the features you need](docs/operations/containers.md#build-with-optional-features).

### Send a request

Try the deployment in **Sandbox**. [Create a key](docs/operations/enterprise.md#4-approve-deploy-and-verify-a-model), set `INFERIA_API_KEY` privately and replace `support-chat` with the deployment name.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"support-chat","stream":true,
       "messages":[{"role":"user","content":"What is a GPU?"}]}'
```

## Go live

[Check model support](docs/operations/model-support.md) for chat, speech, images, video, OCR and search. [Measure capacity](docs/operations/load-testing.md#find-a-rate-for-the-capacity-planner) and [test recovery](docs/operations/acceptance.md) before opening access. [Publish selected models to a distributor](docs/operations/distribution.md#openrouter-handoff) once the partner approves your endpoint.

## Recent releases

| Date (UTC) | Version | Highlights |
| --- | --- | --- |
| 2 Jan 2027 | [0.2.2](https://github.com/InferiaAI/InferiaLLM/releases/tag/v0.2.2) | Kubernetes drain protection, more accurate scaling signals and a four-worker recovery test. |
| 2 Jan 2027 | [0.2.1](https://github.com/InferiaAI/InferiaLLM/releases/tag/v0.2.1) | Clean installation checks, worker recovery and API key revocation fixes. |
| 2 Jan 2027 | [0.2.0](https://github.com/InferiaAI/InferiaLLM/releases/tag/v0.2.0) | Versioned operator guide, Linux worker downloads and matching plugin packages. |

[All releases](https://github.com/InferiaAI/InferiaLLM/releases) · [Upgrades](docs/operations/platform.md#upgrade-and-rollback) · [Apache 2.0](LICENSE) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)
