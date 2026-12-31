# Worker architecture

A single worker process runs on each attached host. The control plane tells it which models to load over a persistent WebSocket. Inference arrives separately over HTTP. Model containers run alongside the worker on the host's Docker daemon.

## Startup and recovery

1. [The entry point](../cmd/worker/main.go) validates [environment settings](../internal/config/config.go), opens the worker token store, connects to Docker and prepares the model network.
2. [Telemetry](../internal/telemetry) reports host capacity. GPU discovery uses `nvidia-smi` when available and otherwise counts NVIDIA devices in `/dev`. The fallback can report a generic model and unknown memory. See the [sample settings](../.env.sample) for inventory overrides.
3. A new worker exchanges its one-time bootstrap token at `/v1/workers/register`. [The token store](../internal/auth/store.go) persists the returned credential so the same worker can reconnect after restart. The gateway URL normally includes the `/api` prefix.
4. [The control channel](../internal/control/channel.go) connects to `/v1/workers/channel` with that credential. The worker sends host information, receives the control plane's `Hello` with a channel ID, and sends periodic heartbeats. Reconnect attempts back off with jitter.
5. [Readiness](../internal/healthz/healthz.go) belongs to the current connection. A missing handshake times out after 15 seconds. A WebSocket ping every 15 seconds has a 5-second response timeout. Disconnects immediately clear readiness when detected. Liveness stays independent of the control plane.

## Deployment and inference

| Component | Responsibility |
|---|---|
| [Dispatcher](../internal/dispatcher) | Applies model load and unload commands and collects deployment metrics for heartbeats. |
| [Recipes](../internal/runtime/recipes) | Build validated container launch plans. [vLLM settings](../internal/config/vllm) supply GPU-dependent defaults. |
| [Runtime](../internal/runtime) | Reuses local images or pulls missing images, starts model containers through the [Docker client](../internal/runtime/dockerclient), checks engine readiness and stops deployments. |
| [Inference proxy](../internal/inference) | Serves `/v1/*` requests after [pool token authentication](../internal/auth/middleware.go) and selects the local deployment using `X-Inferia-Deployment-Id`. |
| [Metrics](../internal/metrics) | Collects request and engine measurements. |
| [Administration](../internal/admin) and [shell bridge](../internal/shellbridge) | Dashboard logs and interactive sessions use the control channel. Direct HTTP WebSockets stay disabled unless `ENABLE_DIRECT_ADMIN_WS=true` gives pool inference token holders access. Use a dedicated host and a private control network because the worker controls the Docker socket. |

Use the [worker guide](../README.md) for image builds, registration, operational checks and tests.
