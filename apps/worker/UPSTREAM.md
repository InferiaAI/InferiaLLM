# Worker provenance

Imported from [InferiaAI/inferia-worker v0.2.11](https://github.com/InferiaAI/inferia-worker/tree/3ec1e6ff89708028d115385dd9c424a907eda173). The upstream README declares [Apache-2.0](../../LICENSE).

This checkout incorporates the four fixes through [upstream commit 6e41b92](https://github.com/InferiaAI/inferia-worker/compare/3ec1e6ff89708028d115385dd9c424a907eda173...6e41b9261820ce6f139302e360f25377d842f739) with local adaptations.

- The standard gateway base URL includes `/api`. Registration and the control channel preserve the supplied path. Use a root URL only for a gateway served at the root.
- Workers reuse an image already on the node. By default a missing image or a failed inspection falls back to pulling. Set `INFERIA_ENGINE_PULL_POLICY=never` on preloaded hosts. Refresh mutable tags explicitly on each host. Offline deployment also requires the model artifacts to be accessible.
- Direct `/v1/logs` and `/v1/shell` WebSockets are disabled by default. Dashboard sessions use the control channel. Enabling `ENABLE_DIRECT_ADMIN_WS=true` gives every pool inference token holder direct logs and shell access.
- vLLM honors explicit precision settings and caps context length when the controller supplies the model limit. GPU profiles determine sizing. This checkout also leaves cache precision and weight dtype to the engine by default, supports immutable Hugging Face revisions and gives vLLM 0.22.1 time to drain active requests.

The Go module path points to `apps/worker` in this repository. All worker imports resolve locally. This checkout updates the Go toolchain and dependency checksums, uses the split Moby API and client modules, and pins the worker builder and runtime images by digest. The upstream release workflows are excluded. The documentation, environment example, Docker build context and standalone Compose settings target this monorepo.

The Moby client negotiates Docker Engine API 1.40 or later. Keep the host daemon patched independently. The worker tests exercise the SDK against a local HTTP stub. Run the integration suite on an isolated daemon before upgrading a fleet.

The local worker uses the active WebSocket handshake for readiness, checks for silent peers and clears readiness on disconnect. The control-channel and HTTP probe tests cover these changes. Build a new image to deploy them. The upstream `0.2.11` image uses a startup timer.

See the [worker guide](README.md) for build and test commands. Verify registration against the control plane before changing the published worker tag.
