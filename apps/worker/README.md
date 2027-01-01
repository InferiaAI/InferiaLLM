# InferiaLLM worker

This Go agent registers a host with an [InferiaLLM](../../README.md) compute pool, starts model containers and forwards inference to the selected deployment. The source is part of this repository.

## Connect a GPU host

Use a dedicated Linux host with Docker Engine, Docker Compose, NVIDIA drivers and the NVIDIA Container Toolkit. The worker controls the host through the Docker socket. Restrict its inference port to the control plane and use TLS across untrusted networks.

Before requesting a registration token, build the worker on the GPU host from the root of this repository. Use the same revision as the control plane.

```sh
docker build -t inferia-worker:local apps/worker
```

The default Compose bundle uses this local image and disables pulling it. If you manage several hosts, you can [publish a worker image](#publish-a-worker-image) instead.

1. In **Compute Pools**, open a worker pool and choose **Workers → Add worker**. Generate a token for one host and save the supplied `.env` and `compose.yaml` together in a private directory on that host. The `inferiallm worker compose` command can also generate this directory.
2. Set a unique `NODE_NAME`. Check that the worker can reach `CONTROL_PLANE_URL` (typically `https://control.example.com/api`) and that the control plane can reach `WORKER_ADVERTISE_URL` on the published inference port. Keep the pool's generated `INFERENCE_TOKEN` private.
3. From the directory containing the generated files, run

   ```sh
   chmod 600 .env
   docker compose config --quiet
   docker compose up -d
   docker compose logs --tail=60 worker
   ```

4. Confirm the host is connected and its GPU count is correct in **Workers**. A worker built from this checkout returns HTTP 200 at `/healthz` while the process is running. Its `/readyz` endpoint returns HTTP 503 until the control plane acknowledges the current connection, HTTP 200 while connected, and HTTP 503 during reconnection. Check model readiness separately for each deployment.

The worker exchanges the single-use token for a credential stored in the `worker-state` volume. Keep that volume across restarts. A new host or an empty volume requires a fresh bootstrap token. Never share a worker volume across hosts.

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

Pair the bundled [Compose file](docker-compose.yml) with an `.env` based on [.env.sample](.env.sample). To use a registry with this file, set the full image reference and `INFERIA_WORKER_PULL_POLICY=missing`. The bundled example uses a standalone bridge by default. If the control plane is on the same Docker host, set `WORKER_NETWORK` to its existing Docker network name. On that network, use `http://inferia-app:8000/api` and `http://inferia-worker:8080` for the two addresses. For a remote control plane, use routable hostnames.

## Model recipes

The [worker registry](internal/runtime/recipes/recipes.go) chooses the engine image and container port. The standard vLLM recipe matches the [core profile](../../src/orchestration/recipes/engines.yaml) at `docker.io/vllm/vllm-openai:v0.22.1` on port 8000. The worker's vLLM Omni recipe uses `v0.11.0rc1` on port 8000. The dashboard's separate Omni job template uses `v0.23.0` on port 8091. Changing a dashboard image field does not change the worker's built-in recipes. TEI and SGLang have no recipe in this worker release.

The worker uses the GPU family, memory and device count to size batches, context and parallelism. When the controller supplies the checkpoint's native context limit, the worker caps `max_model_len` at that limit. The engine reads the checkpoint's precision and quantization metadata unless you explicitly set `dtype`, `quantization` or `kv_cache_dtype`. Check model and GPU compatibility before overriding them.

For example, set `{"max_num_batched_tokens": 4096, "enable_prefix_caching": false}` in the deployment configuration to limit tokens per batch and disable the worker's default prefix caching. See the [vLLM 0.22.1 CLI](https://docs.vllm.ai/en/v0.22.1/cli/serve/) for supported values. Confirm memory fit and latency on your hardware before rollout.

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
