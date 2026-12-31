# InferiaLLM

Serve models on your own GPUs. Connect compute, deploy an approved model configuration and grant access to your team, customers or distributors.

[Try without a GPU](docs/operations/simulation.md#interactive-preview) · [Architecture](docs/architecture.md) · [Operator guides](docs/README.md) · [Release checks](docs/operations/verification.md) · [Security](SECURITY.md)

**Beta.** The dashboard, gateway, controller, worker and optional customer portal are in this repository. A new installation is private. You supply the hardware, engine images and model weights.

## Quick start

Use a Linux host with Git, Docker Compose v2, BuildKit, Python 3 and curl. The following commands start the app, PostgreSQL and Redis.

```sh
git clone https://github.com/InferiaAI/InferiaLLM.git
cd InferiaLLM
./setup.sh --yes --no-up --public-url http://localhost:8000
docker compose config --quiet
./setup.sh --build
```

Open [the dashboard](http://localhost:8000) with the administrator credentials from setup. Enroll an authenticator, change the initial password and protect the generated secrets. For remote access, [configure HTTPS and the public address](docs/operations/containers.md).

## Connect compute

Open **Setup guide**. A pool groups capacity. Creating one does not start a server or reserve a GPU.

| You already have | Next step |
| --- | --- |
| GPU servers | Choose **Integrations → Compute providers → Self-hosted**. Create a pool, then **Workers → Add worker**. [Build the worker from this checkout](apps/worker/README.md) and verify the connected host and GPU count. |
| A Kubernetes cluster | [Enable the Kubernetes adapter](docs/operations/kubernetes.md). Set the namespace, storage, resource limits, scaling rules and service targets. |
| A model server or router | [Install the managed endpoint plugin](src/orchestration/ADAPTERS.md#attach-a-model-service). Choose **Managed endpoints** and enter the resource ID from your private catalog. |

For a new model, [measure performance](docs/operations/tuning.md) and [approve a recipe](docs/operations/recipes.md) for the pool. The catalog starts empty. In **New deployment**, choose the pool and recipe, review the settings and name the deployment. For an existing service, choose **Connect endpoint**. Once it shows **Running**, test it in **Sandbox**.

## Send a request

Create an API key scoped to the deployment. Set `INFERIA_API_KEY` in your shell and replace `support-chat` with the deployment name.

```sh
curl --fail-with-body -N http://localhost:8000/inf/v1/chat/completions \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"support-chat","stream":true,"max_tokens":64,
       "messages":[{"role":"user","content":"How do I rotate my API key?"}]}'
```

Check for `[DONE]` and confirm the request in **Usage**. Run the [site checks](docs/operations/acceptance.md) and [test peak traffic](docs/operations/load-testing.md) before serving customers.

## Grant access

Use scoped keys for private clients. Enable [Distribution](docs/operations/distribution.md) to open customer signup, restrict registration to invited addresses, or issue separate distributor keys. Set prices and grant prepaid credit manually. Expose only the approved public routes over HTTPS.

**Upgrading an existing installation?** [Review the migration steps](docs/operations/platform.md#upgrade-and-rollback) before changing images. Back up data and keys, check existing Akash leases separately and enable every provider still serving traffic.

[Contributing](CONTRIBUTING.md) · [Apache License 2.0](LICENSE)
