# InferiaLLM worker

This Go agent registers a host with an [InferiaLLM](../../README.md) compute pool, starts model containers and forwards inference to the selected deployment. The source is part of this repository.

## Connect a GPU host

Use a dedicated Linux host with Docker Engine, Docker Compose, NVIDIA drivers and the NVIDIA Container Toolkit. The worker controls the host through the Docker socket. Restrict its inference port to the control plane and use TLS across untrusted networks.

Before requesting a registration token, check the devices on the GPU host. For a [released installation](../../docs/operations/containers.md#install-the-released-core) on Linux x86-64, use the worker image from the same release. Replace `WORKER_DIGEST` with the 64 hexadecimal characters from the worker entry in the release notes. Use this full reference in the downloaded worker `.env` as `INFERIA_WORKER_IMAGE` to pin the image.

```sh
worker=ghcr.io/inferiaai/inferiallm-worker@sha256:WORKER_DIGEST
docker pull "$worker"
docker run --rm --network none --gpus all "$worker" check-gpu
```

For a local build, run these commands at the root of the matching checkout instead.

```sh
docker build -t inferia-worker:local apps/worker
docker run --rm --network none --gpus all inferia-worker:local check-gpu
```

Compare the name, count and memory of the cards with the host inventory. This check needs no registration token, network or Docker socket. If it fails, verify `nvidia-smi` on the host and the [NVIDIA runtime](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/docker-specialized.html) before enrolling. A device count alone cannot size a model. Skip this check on CPU-only hosts.

Setup with `--worker-image` and `--worker-image-tag` generates files that pull the specified registry image if missing. The default local bundle disables pulling. You can also [publish a worker image](#publish-a-worker-image) in your own registry.

1. In **Compute pools**, open a worker pool and choose **Workers → Add worker**. If the platform runs on this GPU host with Docker Compose, select **This GPU host also runs InferiaLLM with Docker Compose**. Generate a token and save `.env` and `compose.yaml` together in a separate private directory on that host. Keep the pool's generated `INFERENCE_TOKEN` private.
2. Set a unique `NODE_NAME` and check the connection.
   - **Same Docker host** — Run `docker network ls` and confirm `WORKER_NETWORK` matches the platform network (normally `deploy_inferia-net`). The generated files use `http://inferia-app:8000/api` with your configured app port and `http://inferia-worker:8080` inside that network. The worker publishes no host port. This leaves the platform's local port 8080 free for orchestration.
   - **Separate host** — Set `CONTROL_PLANE_URL` to a gateway address reachable from the worker (typically `https://control.example.com/api`). The private proxy must forward `POST /api/v1/workers/register` and support WebSocket connections at `/api/v1/workers/channel`. Preserve the `Authorization` header during the upgrade. Set `WORKER_ADVERTISE_URL` to a stable address reachable from the gateway, such as `http://gpu01.internal:8080` on a trusted private network. Restrict `INFERENCE_PORT` (default 8080) to the gateway. The generated worker serves HTTP. Terminate TLS at a private proxy for traffic across untrusted networks.
3. From the directory containing the generated files, run

   ```sh
   chmod 600 .env
   docker compose config --quiet
   docker compose up -d
   docker compose logs --tail=60 worker
   ```

4. Confirm the host is connected and its GPU count is correct in **Workers**. A worker built from this checkout returns HTTP 200 at `/healthz` while the process is running. Its `/readyz` endpoint returns HTTP 503 until the control plane acknowledges the current connection, HTTP 200 while connected, and HTTP 503 during reconnection. Check model readiness separately for each deployment.

The worker exchanges the single-use token for a credential stored in the `worker-state` volume. Keep that volume across restarts. A new host or an empty volume requires a fresh bootstrap token. Never share a worker volume across hosts.

For command-line setup, use `inferiallm worker compose --pool-id "$POOL_ID" --node-name gpu-1 --same-host` on the platform's Docker host. Set `INTERNAL_API_KEY` and `INFERIA_ORG_ID` in the operator environment. For a separate host, replace `--same-host` with `--advertise-url http://gpu-1.internal:8080` and check both addresses before starting. The command writes `.env` and `docker-compose.yml` in `./inferia-worker-deploy`.

## What survives a restart

Closing your terminal or the dashboard leaves the worker running. Enable Docker at boot, keep the worker’s `restart: unless-stopped` setting, and preserve its volume, pool ID, node name and model containers. Keep the control plane and its database available. Use **Deployments** to retire a model before taking a host out of service.

- **Control plane restarts.** The worker keeps serving loaded models. When it reconnects, the control plane confirms which deployments still belong to that host. The worker withdraws and removes its own containers for assignments that ended while disconnected.
- **Worker or GPU host restarts.** The worker finds containers it created, waits for the control plane to confirm each assignment, starts stopped containers as needed and checks the model before routing requests. A model can take minutes to load even when the worker itself is ready. Requests to unavailable models return HTTP 503 with a retry interval.
- **Missing model or failed check.** Inspect `docker compose logs --tail=100 worker` and the model logs in **Deployments**. Correct the failure, restart the worker to retry and send a test request through the gateway. A deleted container needs a fresh deployment.

Upgrade the control plane first. Older model containers lack worker ownership labels and are left alone. Drain and retire those deployments through the old worker, then deploy them again after upgrading. Test this on one host before rolling out to the rest of the pool.

## Use preloaded engine images

For a restricted site, preload each approved engine image on the worker host. Use a connected staging host or a trusted registry mirror and verify the exact reference with `docker image inspect`. In the worker bundle’s `.env`, set `INFERIA_ENGINE_PULL_POLICY=never` to fail immediately when an image is missing. The default `missing` permits a pull. This setting is independent of the worker image policy.

Override a recipe with an immutable reference such as `registry.example.com/engines/vllm@sha256:<64 hex digits>`. Supported variables are `INFERIA_IMAGE_VLLM`, `INFERIA_IMAGE_VLLM_OMNI`, `INFERIA_IMAGE_OLLAMA`, `INFERIA_IMAGE_INFINITY`, `INFERIA_IMAGE_TRITON` and `INFERIA_IMAGE_INFERIA_DIFFUSION`. The legacy diffusion recipe requires a compatible site-supplied image. Recreate the worker after changing these settings. Stage model weights separately and test a cold start with external access blocked.

The [worker registry](internal/runtime/recipes/recipes.go) pins vLLM 0.22.1, Ollama 0.40.26 and Infinity 0.0.80 by multi-architecture digest. Use the full image references from the registry when staging these engines.

Triton is disabled until you set `INFERIA_IMAGE_TRITON` to a pinned image containing your model repository at `/models`. The worker starts `tritonserver --model-repository=/models` without mounting or downloading model files. An example site Dockerfile follows.

```dockerfile
FROM nvcr.io/nvidia/tritonserver:26.12-py3@sha256:2de2cd8f09be251d1f26933b64f404e67dab1b479368a5dbfd8cd7e77654164e
COPY models/ /models/
```

Set the worker variable to the digest of your built image. Approve only models it contains. Check driver compatibility and verify each model at `/v2/models/<name>/ready` on the engine before routing traffic. The worker probes server readiness only.

## Publish a worker image

The [release workflow](../../.github/workflows/publish.yml) builds and scans both images from the same revision for GHCR and Docker Hub. On a manual run, choose one destination and specify a tag. For GHCR, look for `ghcr.io/inferiaai/inferiallm-worker:sha-<full-commit>` alongside the console image with the same tag. Check both digests in the successful run summary before rollout. A local build does not publish these images.

Automated cloud provisioning requires a published image. Build it from this checkout in your image pipeline, push it to your registry with an immutable release tag, and ensure each new host can authenticate to that registry before bootstrap. Set the repository and tag separately in the **control plane** environment.

```dotenv
INFERIA_WORKER_IMAGE=registry.example.com/team/inferia-worker
INFERIA_WORKER_IMAGE_TAG=release-123
```

You can also pass `--worker-image` and `--worker-image-tag` during setup. Setup preserves existing image settings when regenerating the environment. To migrate an existing installation to local builds, set the repository to `inferia-worker` and tag to `local`, restart the control plane, and rebuild each worker. Preserve the worker volume when recreating containers.

Generated bundles use the full image reference in the **worker** environment. An explicit registry image is pulled if missing. To override the image for one bundle, use `inferiallm worker compose --worker-image registry.example.com/team/inferia-worker:release-123` with the usual pool and host arguments.

## Manual setup

The bundled [Compose file](docker-compose.yml) and [.env.sample](.env.sample) target a separate GPU host. To use a registry, set the full image reference and `INFERIA_WORKER_PULL_POLICY=missing`. If the platform shares the host, use [the generated same-host files](#connect-a-gpu-host) to avoid publishing a conflicting port.

## Model recipes

The [worker registry](internal/runtime/recipes/recipes.go) chooses the engine image and container port. The standard vLLM recipe matches the [core profile](../../src/orchestration/recipes/engines.yaml) at `docker.io/vllm/vllm-openai:v0.22.1` on port 8000. TEI and SGLang have no recipe in this worker release.

The worker uses the GPU family, memory and device count to size batches, context and parallelism. When the controller supplies the checkpoint's native context limit, the worker caps `max_model_len` at that limit. The engine reads the checkpoint's precision and quantization metadata unless you explicitly set `dtype`, `quantization` or `kv_cache_dtype`. Check model and GPU compatibility before overriding them.

For example, set `{"max_num_batched_tokens": 4096, "enable_prefix_caching": false}` in the deployment configuration to limit tokens per batch and disable the worker's default prefix caching. See the [vLLM 0.22.1 CLI](https://docs.vllm.ai/en/v0.22.1/cli/serve/) for supported values. Confirm memory fit and latency on your hardware before rollout.

### Image, video and speech generation

1. Choose a [vLLM-Omni CUDA image](https://docs.vllm.ai/projects/vllm-omni/en/stable/getting_started/installation/gpu/) that supports your model. Use an image without a default entrypoint. The worker runs `vllm serve <owner/repo> --omni --host 0.0.0.0 --port 8000` and checks `/health`.
2. Set `INFERIA_IMAGE_VLLM_OMNI=registry.example.com/team/omni@sha256:<64 lowercase hex digits>` in each GPU worker's environment. Replace the example with your verified image reference and recreate the workers. For automatic AWS provisioning, set the same variable in the control plane and the provisioning process before adding hosts. Existing hosts keep their original settings.
3. Approve a recipe with `engine: vllm-omni`, `source: release` and one of `image_generation`, `video_generation` or `audio_generation` as its model type. Use a public Hugging Face model with built-in support. The release label identifies your configuration. It does not pin the weights. Models requiring remote code or extra startup flags need a separately managed endpoint.
4. Run one request for the selected task on the target GPU before opening access. For speech synthesis, use a voice the model supports. For transcription, use a compatible speech recognition model with the standard vLLM recipe.

## Drain active streams

On model unload the proxy stops accepting new requests for that deployment. The standard vLLM 0.22.1 recipe sets `--shutdown-timeout 90` and allows [Docker 105 seconds to stop the model](https://docs.docker.com/reference/cli/docker/container/stop/). Omni and other engines retain their existing ten-second stop budget. Recreate existing model containers with the rebuilt worker to pick up these settings.

For planned maintenance, move traffic to a healthy replica and unload the model before stopping its worker. The worker proxy allows up to 110 seconds for active connections on SIGTERM. The bundled Compose file, generated Compose file and EC2 bootstrap give the worker container 120 seconds. Use at least that much grace in other supervisors. Forced stops and requests exceeding the drain window can still interrupt a stream.

## Verify changes

Run these checks from `apps/worker` using the toolchain specified in [go.mod](go.mod).

```sh
go mod verify
go test -race ./...
go vet ./...
go run golang.org/x/vuln/cmd/govulncheck@v1.11.0 -scan module -C cmd/worker
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o bin/worker ./cmd/worker
```

The optional `make test-integration` target needs an isolated Docker daemon. See the [package layout](docs/structure.md) and [upstream release record](UPSTREAM.md).

## License

[Apache-2.0](../../LICENSE)
