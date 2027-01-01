# Deploy Qwen4 on one GPU

This example serves text with [Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) on a dedicated NVIDIA H200 with 141 GB of memory. Use a [single-host installation](../../README.md#quick-start), with compatible NVIDIA drivers and the NVIDIA Container Toolkit. Allow for about 114 GB of weights, plus the serving image and working space.

The [example](../../deploy/compose.qwen4.yaml) runs a private model server alongside InferiaLLM and saves the weights for reuse. It runs code from the model repository. Review the [pinned files](https://huggingface.co/Qwen/Qwen4-35B-A3B/tree/c93e56b88723044caa5fb44d752795e41f7a0cc8) before starting. Use a trusted test installation because anyone allowed to register a deployment there can connect to this server.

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

Use `qwen4-chat` as the model in the [streaming request](../../README.md#send-a-request). See [stop, restart and storage](containers.md#qwen4-on-a-single-host) for ongoing operation. This example registers a server. For scheduled replicas use a [Kubernetes pool](fleet.md).
