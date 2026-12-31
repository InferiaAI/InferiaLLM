# Release verification

For a particular build, start with its [release](https://github.com/InferiaAI/InferiaLLM/releases) and [checks](https://github.com/InferiaAI/InferiaLLM/actions/workflows/test.yml). Match the release commit to the console and worker. The Python package uses `0.2.0b2` for `v0.2.0-beta.2`. The optional plugin wheels require the same core version.

The current checks cover Python 3.12 and 3.15, the minimum core install on 3.11, PostgreSQL 15 and 19 startup and restart, and simulated inference. The Qwen4 checks validate the Compose configuration without downloading the model. Run the [example](../../README.md#deploy-qwen4-on-one-gpu) on the target GPU before quoting throughput or opening access.

The [release workflow](../../.github/workflows/publish.yml) runs the suite once per release. Its Python, GHCR and Docker Hub jobs all depend on that result. Each registry job checks the console and worker images before signing in. A manual run defaults to building the Python packages without publishing. Choose a single destination for a retry. Prereleases leave the `latest` tag unchanged.

## Earlier local checks

Local checks on 31 December 2026, starting from InferiaLLM commit `2f04b580`. These results describe the working tree on the test host. They are not a customer capacity commitment, a security certification or a record of a live rollout.

| Area | Result | What remains |
| --- | --- | --- |
| Python 3.12 | 4,363 passed on the main run. All 21 skipped cases passed separately with local prerequisites. Both plugin packages passed all 25 tests. | Repeat the Python 3.11 and 3.12 checks on the release commit |
| Dashboard and sidecar | 598 dashboard tests, lint, TypeScript and the production build passed. Four sidecar tests passed. A local launch also verified health and shutdown without npm at runtime. The retired Akash API responds with 410. | Test each installed provider with its own network and access controls |
| Worker | Module verification, vet, 16 race-tested Go packages and a static Linux amd64 build passed. A native worker registered, sent heartbeats and disconnected against a simulated Docker API. Separate checks covered token replay rejection, node limits and a delayed load acknowledgement. | Test the rebuilt worker on a dedicated Docker host and physical GPUs |
| SQL | Upgraded the original 29 migrations to 37 with two simultaneous runners, replayed them and checked every index. Separate checks covered provider ID preservation, scoped key retirement, daily counters larger than 32 bits, read-only reporting, pool recovery and timeouts. | Verify failover, replica delay and migration time on a production-sized restore |
| Deployment | Checked environment generation, Compose interpolation, three configurable listener ports and strict Kubernetes 1.33 schema validation of 13 objects. Built the UI, three Python wheels and the worker. | Check the [image scans](../../.github/workflows/security.yml) for the release commit, then test on the target cluster. No local Docker daemon or live cluster was available. |
| Inference | [The packaged beta](simulation.md#current-gateway-result) completed 6,200 synthetic streams and counted 155,000 tokens. The previous attempt missed five scheduled sends. A separate check served an existing managed deployment with the controller offline, drained a stream for maintenance and tested a database restore. | Check realistic prompts, mixed tenants, autoscaling, cache reuse, overload and long-duration operation |
| Sales | [Customer and distributor checks](simulation.md#commercial-and-worker-checks) covered registration controls, concurrent invitation redemption, account balances, streaming settlement and a partner statement checked against the ledger. | External payment collection, customer recovery, partner onboarding and dispute handling |
| Dependencies | `uv audit --locked` reported no known advisories in 113 third-party packages. Full npm audits for both applications and the Go worker module check reported none. Workflow syntax passed actionlint. | Rescan at deployment. Review transitive licenses, maintenance status, platform images and site-supplied software. Fiber v2 remains deprecated. |

## Operator walkthrough

Signed into the local preview with a one-time code. A newly created self-hosted pool displayed **Awaiting worker** with zero connected hosts. A configured managed pool showed its running deployment. The 800-GPU example in **Capacity planner** displayed 6,400 users in the peak minute with its hypothetical inputs.

The initial **Usage** page requested four reports at once and exceeded the default two-report limit. The corrected dashboard uses one slot per tab. After the load run and five additional test calls, the page showed 6,205 successful requests and 155,149 tokens. Filtering to the primary deployment showed 6,204 requests. The service targets, second history page, customer portal, separate charges by channel and distributor CSV download were checked in the browser.

The browser walkthrough checked all 18 dashboard destinations. **Integrations → Compute providers** opens the worker form or the existing endpoint form. The latter reached review using a resource ID. The organization page now tolerates policies without modification timestamps. Daily limits and usage loaded in the preview.

The packaged acceptance run also checked 150 synthetic streams, normal and streaming chat, denial of anonymous inference, comparison of two deployments, and transcription, chat and speech with synthetic audio. These checks exercise routing. Real model quality and media performance require physical deployment tests.

## Checks on the target infrastructure

| Deployment choice | Site check |
| --- | --- |
| [Workers](../../apps/worker/README.md) | Inspect each card’s model and memory after a heartbeat. Disconnect one host and verify stale readings no longer supply a pool estimate. Kubernetes node label discovery is separate and is not automatic. |
| [Restricted networks](kubernetes.md) | Stage images and model weights on each eligible node. Deny external egress and start a fresh replica. Worker pull policy and a local kind preload do not distribute artifacts across a fleet. Kubernetes Ollama still needs a reachable model source. |
| [Kubernetes](kubernetes.md) | Roll out new Secrets and ingress controls. Check unauthenticated engine traffic is denied. Test the first request after a cold start. Replace old IP-based NodePort endpoints and rotate a node. |
| [Autoscaling](platform.md#detect-missing-kubernetes-replicas) | Simulate a scheduling failure and check that alerts reach the on-call team. Use cluster metrics to compare ready and desired replicas. The application’s Running state alone cannot establish capacity. |
| [Inference recipes](recipes.md) | Verify that the chosen adapter supports the runtime and hardware. The worker has no built-in SGLang recipe. Benchmark an existing service independently before connecting it. |

## Interpreting the scale tests

The [million-event check](simulation.md#measure-the-daily-usage-writer-independently) isolated one counter writer on a temporary table. The [billion-request example](capacity.md) is a sizing calculation. Neither measures a million or billion end-to-end inferences. The [shared-host runs](simulation.md#earlier-gateway-measurements) document missed targets and lost connections. During overload, some operational usage records were incomplete. Use the separate ledger for paid usage.

Use [the setup guide](../../README.md#quick-start), [contributor checks](../../CONTRIBUTING.md), [security policy](../../SECURITY.md) and [GPU-free lab](simulation.md) to repeat the checks. Before external release, attach the actual image digests and test evidence to the deployed version and verify the [operating controls](security.md).
