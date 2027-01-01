# InferiaLLM documentation

Start with the [32-GPU walkthrough](operations/fleet.md) if Kubernetes manages your servers. For dedicated Linux machines, [install a worker](../apps/worker/README.md) on each host. If your model already has an API, [connect the endpoint](operations/enterprise.md#3-connect-capacity-once).

| Task | Read |
| --- | --- |
| Evaluate the product | [Requirements and roles](product/requirements.md) · [Release checks](operations/verification.md) |
| Walk through the product locally | [Preview without a GPU](operations/simulation.md#interactive-preview) |
| Run a data center fleet | [NVIDIA fleet](operations/fleet.md) · [AMD Instinct fleet](operations/amd.md) |
| Serve Qwen4 on one H200 | [Start the model, connect it and send a request](operations/qwen4.md) · [Operate the example](operations/containers.md#qwen4-on-a-single-host) |
| Bring a site online | [First visit](operations/acceptance.md) · [Site check](operations/site.md) · [Enterprise setup](operations/enterprise.md) · [Architecture](architecture.md) · [Scaling](operations/platform.md) · [Access](operations/auth.md) |
| Install and configure | [Compose](operations/containers.md) · [Kubernetes](operations/control-plane.md) · [Compute adapters](../src/orchestration/ADAPTERS.md) · [Operator API](../src/orchestration/API.md) |
| Publish a recipe | [Approval and rollout](operations/recipes.md) · [Measure performance](operations/tuning.md) · [Multi-model](operations/multi-model.md) |
| Serve models | [Model and file support](operations/model-support.md) · [OCR and search](operations/documents.md) · [Workers](../apps/worker/README.md) · [vLLM on Kubernetes](operations/kubernetes.md) · [Routing](operations/gateway-routing.md) |
| Plan and test capacity | [Capacity and break-even costs](operations/capacity.md) · [Load testing](operations/load-testing.md) |
| Sell inference | [Customer and distributor accounts](operations/distribution.md) · [Move traffic gradually or set a backup](operations/rollouts.md) · [Resumable video](operations/video-jobs.md) |
| Manage risk and changes | [Controls and evidence](operations/security.md) · [Upgrade and rollback](operations/platform.md#upgrade-and-rollback) · [Security reports](../SECURITY.md) |

For background on older installations, see the [archived design notes](https://github.com/InferiaAI/InferiaLLM/tree/2f04b5801a49dd88e1d2488cadadf46b1040a7ab/docs).
