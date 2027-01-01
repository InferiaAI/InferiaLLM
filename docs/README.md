# Run InferiaLLM

Start with a [local preview](operations/simulation.md#interactive-preview) or the [first site visit](operations/acceptance.md). See [how requests reach a GPU](architecture.md) and [who manages each step](product/requirements.md).

## Connect your hardware

| Your setup | Start here |
| --- | --- |
| Kubernetes | [32 NVIDIA GPUs](operations/fleet.md) · [AMD Instinct](operations/amd.md) · [Cluster settings](operations/kubernetes.md) |
| Dedicated servers | [Install the worker](../apps/worker/README.md) · [Qwen4 on one H200](operations/qwen4.md) |
| A model already serving requests | [Connect its private endpoint](operations/enterprise.md#3-connect-capacity-once) |

## Launch a service

1. [Install with Compose](operations/containers.md) or [deploy on Kubernetes](operations/control-plane.md). Set up [enterprise access](operations/enterprise.md) and [sign-in](operations/auth.md).
2. Check [supported models](operations/model-support.md), [approve a recipe](operations/recipes.md) and [test its answers](operations/quality.md). For specialized tasks see [OCR and search](operations/documents.md) or [multi-model inference](operations/multi-model.md).
3. [Measure throughput](operations/load-testing.md), [tune the model](operations/tuning.md) and [plan capacity and costs](operations/capacity.md).
4. [Give teams, customers or distributors access](operations/distribution.md). [Move traffic gradually](operations/rollouts.md) and [recover interrupted video jobs](operations/video-jobs.md).

## Operate the site

| Task | Guides |
| --- | --- |
| Scale and route requests | [Scaling](operations/platform.md) · [Routing](operations/gateway-routing.md) |
| Check a release or installation | [Release checks](operations/verification.md) · [Site checks](operations/site.md) · [Upgrades and rollback](operations/platform.md#upgrade-and-rollback) |
| Protect customer data | [Controls and evidence](operations/security.md) · [Report a security issue](../SECURITY.md) |
| Automate deployments | [Operator API](../src/orchestration/API.md) · [Compute adapters](../src/orchestration/ADAPTERS.md) |
