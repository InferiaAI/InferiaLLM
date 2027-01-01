# Release verification

For a particular build, start with its [release](https://github.com/InferiaAI/InferiaLLM/releases) and [checks](https://github.com/InferiaAI/InferiaLLM/actions/workflows/test.yml). Match the release commit to the console and worker. The optional plugin wheels require the same core version.

The current checks cover Python 3.12 and 3.15, the minimum core install on 3.11, PostgreSQL 15 and 19 startup and restart, and simulated inference. The Qwen4 checks validate the Compose configuration without downloading the model. Run the [example](qwen4.md) on the target GPU before quoting throughput or opening access.

The [release workflow](../../.github/workflows/publish.yml) runs the suite once per release. Its Python, GHCR and Docker Hub jobs all depend on that result. Each registry job checks the console and worker images before signing in. A manual run defaults to building the Python packages without publishing. Choose a single destination for a retry. Prereleases leave the `latest` tag unchanged.

## What to verify before rollout

| Check | Pass condition |
| --- | --- |
| Build | The console and worker share the release commit. The core and installed plugins report the same version. Confirm the release files and image digests before installation. |
| [Dashboard and portal](simulation.md#interactive-preview) | Login, invitation-only registration, scoped requests, rotation, revocation and distributor charges work on a disposable site. Check the operator console is unreachable on the public origin. |
| [Gateway](simulation.md#disposable-lab) | Save the scheduled, attempted and completed counts, timing percentiles and failed attempts. Compare successful calls with the ledger and confirm privacy settings. Repeat with a controller restart. |
| [32-GPU example](fleet.md) | Validate the actual quota and deployment profile, observe scale-out and scale-in and repeat at peak with one host unavailable. A rendered manifest or simulator cannot measure GPU performance. |
| [Recovery](acceptance.md) | Start a worker with its saved identity, verify the controller confirms the assigned model, and test a stream after the engine is healthy. Restore a backup in an isolated environment. |

## Checks on the target infrastructure

| Deployment choice | Site check |
| --- | --- |
| [Workers](../../apps/worker/README.md) | Inspect each card’s model and memory after a heartbeat. Disconnect one host and verify stale readings no longer supply a pool estimate. Kubernetes node label discovery is separate and is not automatic. |
| [Restricted networks](kubernetes.md) | Stage images and model weights on each eligible node. Deny external egress and start a fresh replica. Worker pull policy and a local kind preload do not distribute artifacts across a fleet. Kubernetes Ollama still needs a reachable model source. |
| [Kubernetes](kubernetes.md) | Roll out new Secrets and ingress controls. Check unauthenticated engine traffic is denied. Test the first request after a cold start. Replace old IP-based NodePort endpoints and rotate a node. |
| [Autoscaling](platform.md#detect-missing-kubernetes-replicas) | Simulate a scheduling failure and check that alerts reach the on-call team. Use cluster metrics to compare ready and desired replicas. The application’s Running state alone cannot establish capacity. |
| [Inference recipes](recipes.md) | Verify that the chosen adapter supports the runtime and hardware. The worker has no built-in SGLang recipe. Benchmark an existing service independently before connecting it. |

## Interpreting the scale tests

The [million-event check](simulation.md#measure-the-daily-usage-writer-independently) isolated one counter writer on a temporary table. The [billion-request example](capacity.md) is a sizing calculation. Neither measures a million or billion end-to-end inferences. Run the [gateway test](simulation.md#test-the-gateway-under-load) and record missed sends, dropped streams and recovery. Operational usage records can be incomplete under overload. Reconcile paid requests against the ledger.

Use [the setup guide](../../README.md#quick-start), [contributor checks](../../CONTRIBUTING.md), [security policy](../../SECURITY.md) and [GPU-free lab](simulation.md) to repeat the checks. Before external release, attach the actual image digests and test evidence to the deployed version and verify the [operating controls](security.md).
