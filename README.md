<p align="center">
  <img src="./apps/dashboard/public/logo.svg" width="246" alt="InferiaLLM">
</p>

InferiaLLM helps data centers and GPU clouds run inference on their own hardware. Use one API for [chat, speech, images and video](docs/operations/model-support.md), [document OCR and search](docs/operations/documents.md). Serve internal teams, sell access to customers or supply third-party routers.

<p align="center">
  <a href="./docs/operations/simulation.md#interactive-preview">Try without GPUs</a> &nbsp;·&nbsp;
  <a href="./docs/architecture.md">Architecture</a> &nbsp;·&nbsp;
  <a href="./docs/README.md">Operator guides</a> &nbsp;·&nbsp;
  <a href="https://github.com/InferiaAI/InferiaLLM/releases">Releases</a>
</p>

![GPU servers connect to InferiaLLM for deployment, routing and usage tracking across three access channels.](./docs/inference.svg)

## Choose a deployment

| Your infrastructure | Example |
| --- | --- |
| [32 NVIDIA GPUs](docs/operations/fleet.md) or [32 AMD Instinct GPUs](docs/operations/amd.md) | Run Qwen3 8B on Kubernetes. Keep four copies warm, scale to 24 and leave eight GPUs for maintenance. |
| [Dedicated GPU servers](apps/worker/README.md) | Install a worker per host and deploy an [approved recipe](docs/operations/recipes.md) to the pool. |
| [One NVIDIA H200](docs/operations/qwen4.md) | Start Qwen4, connect its private endpoint and test a streamed reply. |
| [Existing model service](docs/operations/enterprise.md#3-connect-capacity-once) | Connect its endpoint and manage access without moving the model. |

## Quick start

On a Linux host with Git, Docker Compose v2, BuildKit, Python 3 and curl, start a private installation.

```sh
git clone --depth 1 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
./setup.sh --yes --build --public-url http://localhost:8000
curl --fail http://localhost:8000/readyz
```

Open the [dashboard](http://localhost:8000). Sign in with `SUPERADMIN_EMAIL` and `SUPERADMIN_PASSWORD` from the private `.env` file and change the initial password. Follow **Setup guide** to connect compute and launch a model. Installation allocates no GPUs.

### Send a request

Test the model in **Sandbox**. For an application, [create a scoped key](docs/operations/distribution.md#prepare-the-service) and replace `support-chat` with your deployment name.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"support-chat","stream":true,
       "messages":[{"role":"user","content":"What is a GPU?"}]}'
```

In **Overview**, select the model to compare time to first token, output speed and traffic.

## Go live

[Check answers](docs/operations/quality.md), [measure capacity](docs/operations/load-testing.md#find-a-rate-for-the-capacity-planner) and [test recovery](docs/operations/acceptance.md) before promising a service level. [Set up HTTPS](docs/operations/containers.md) and keep the console private.

[Set prices](plugins/hosted/README.md) and [enable the customer portal](docs/operations/distribution.md). In **Distribution**, invite employees, open registration at `/api/hosted/` or [choose models and request limits for each distributor](docs/operations/distribution.md#set-access-and-limits).

[Apache 2.0](LICENSE) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Upgrades](docs/operations/platform.md#upgrade-and-rollback)
