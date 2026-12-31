# InferiaLLM

InferiaLLM is a self-hosted platform that helps data centers, GPU cloud providers and enterprises serve large language models at scale. Connect your GPUs and deploy models behind one API. Keep access private, sell inference directly to customers or distribute it through third-party routers.

![InferiaLLM connects your GPU servers to private apps, direct customers and third-party routers.](https://raw.githubusercontent.com/InferiaAI/InferiaLLM/main/docs/inference.svg)

[Try without a GPU](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/simulation.md#interactive-preview) · [Operator guides](https://github.com/InferiaAI/InferiaLLM/tree/main/docs) · [Architecture](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/architecture.md) · [Releases](https://github.com/InferiaAI/InferiaLLM/releases)

## Quick start

Use a Linux host with Git, Docker Compose v2, BuildKit, Python 3 and curl. This starts the dashboard, API, PostgreSQL and Redis. It leaves your GPUs free until you start a model.

```sh
git clone --branch v0.2.0-beta.2 --depth 1 https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
./setup.sh --yes --build --public-url http://localhost:8000
curl --fail http://localhost:8000/readyz
```

Open [the dashboard](http://localhost:8000) on that host. Sign in with the administrator credentials printed by setup, connect your authenticator and change the initial password. Keep `.env` private. For a remote site, [set up HTTPS](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/containers.md) and use your site address during setup.

## Deploy Qwen4 on one GPU

This example serves text with [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) on a dedicated NVIDIA H200 with 141 GB of memory. Use the same Linux host as above, with compatible NVIDIA drivers and the NVIDIA Container Toolkit. Allow for about 114 GB of weights, plus the serving image and working space.

The [example](https://github.com/InferiaAI/InferiaLLM/blob/main/deploy/compose.qwen4.yaml) runs a private model server alongside InferiaLLM and saves the weights for reuse. It runs code from the model repository. Review the [pinned files](https://huggingface.co/Qwen/Qwen4-35B-A3B/tree/c93e56b88723044caa5fb44d752795e41f7a0cc8) before starting. Use a trusted test installation because anyone allowed to register a deployment there can connect to this server.

**1. Start the model.** Run this once after a fresh install. If `.env` already sets `COMPOSE_FILE`, append `:deploy/compose.qwen4.yaml` to that setting instead of adding a second line.

```sh
printf '\nCOMPOSE_FILE=docker-compose.yml:deploy/compose.qwen4.yaml\n' >> .env
docker compose up -d --wait --wait-timeout 3700
docker compose ps qwen4
```

Wait for `healthy`. The first download can take a while. Check progress with `docker compose logs -f qwen4`.

**2. Connect it.** Open **Deployments → New deployment → Connect endpoint**.

| Field | Enter |
| --- | --- |
| Model type | Text generation |
| Endpoint URL | `http://qwen4:8000/v1` |
| Model ID | `qwen4-35b-a3b` |
| API key | Leave empty for this private example |
| Deployment name | `qwen4-chat` |

Choose **Register endpoint**. In **Sandbox**, select `qwen4-chat` and send a short prompt. A reply confirms the full path from the dashboard to the GPU. Applications use the deployment name, so you can keep the server address private.

## Send a request

For a private test, choose **API Keys → Create Key** and save the key as `INFERIA_API_KEY` in your shell. The dashboard creates an organization-wide key. Use [a key limited to one deployment](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/distribution.md#prepare-the-service) for a shared application.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-chat","stream":true,"max_tokens":128,
       "messages":[{"role":"user","content":"What is a GPU? Answer in one sentence."}]}'
```

Look for the answer followed by `[DONE]`. In **Overview**, select the model to compare request volume with the wait for the first token. **Usage** separates that wait from output speed and total request duration.

## Use your own infrastructure

| What you have | Where to start |
| --- | --- |
| GPU servers | Create a **Self-hosted** pool in **Compute pools**. A pool is an empty group until a [worker](https://github.com/InferiaAI/InferiaLLM/blob/main/apps/worker/README.md) connects. Choose **Workers → Add worker**, confirm the GPU count and [approve a model and its settings](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/recipes.md). |
| A Kubernetes cluster | [Connect the cluster](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/kubernetes.md), set the minimum and maximum number of copies and choose how long requests can wait. |
| A running model server | Use **Connect endpoint** with its HTTPS address, model ID and credentials. The server owner controls GPU allocation and scaling. |

## Plan for peak traffic

1. [Test one copy of the model](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/tuning.md) with typical prompts and response lengths. Measure how many requests per second it can handle within your response time target.
2. Enter that rate, your GPU layout and the number of spare hosts in **Capacity planner**. Include the measured gateway limit to see which part of the system will reach capacity first.
3. [Verify the installation](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/acceptance.md) at peak load. Repeat the test with a host offline before opening access.

## Give customers access

New installations start private. [Enable the customer portal](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/distribution.md#prepare-the-service) and set prices for the models you want to offer. In **Distribution**, open registration or invite specific people, grant credit and issue a separate key for each distributor.

Customers sign up at `/api/hosted/` on your public site. They save their key once and use `/api/hosted/v1` as the API base. Keep the administrator dashboard private.

**Beta** · The dashboard, gateway, worker and optional plugins ship from this repository. Keep them on the same release. Check the installed version with `docker compose exec app inferiallm --version`.

## License

InferiaLLM is open source under the [Apache License 2.0](https://github.com/InferiaAI/InferiaLLM/blob/main/LICENSE), [approved by the Open Source Initiative](https://opensource.org/license/apache-2.0). Model weights are downloaded separately. Check the [Qwen4 license](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/c93e56b88723044caa5fb44d752795e41f7a0cc8/LICENSE) or the license for your chosen model.

[Upgrades and rollback](https://github.com/InferiaAI/InferiaLLM/blob/main/docs/operations/platform.md#upgrade-and-rollback) · [Security](https://github.com/InferiaAI/InferiaLLM/blob/main/SECURITY.md) · [Contributing](https://github.com/InferiaAI/InferiaLLM/blob/main/CONTRIBUTING.md)
