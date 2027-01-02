# InferiaLLM operator guide

[See how a request reaches a GPU](architecture.md) or [test a release without GPUs](operations/simulation.md#test-a-release). For a first installation, follow [Bring a site online](operations/enterprise.md) from setup through your first verified request.

## Choose your starting point

| I have… | Start here | Confirm it worked |
| --- | --- | --- |
| A test machine without GPUs | [Simulate four Kubernetes workers](operations/simulation.md#test-a-four-node-kubernetes-fleet) | Cache hits, scaling, recovery and usage match the client’s results. |
| Dedicated or rented Linux servers | [Install with Compose](operations/containers.md) and [connect a worker](../apps/worker/README.md) | The pool shows a connected host and the expected GPUs. |
| A Kubernetes cluster | [Run the platform](operations/control-plane.md), then follow the [NVIDIA](operations/fleet.md) or [AMD Instinct](operations/amd.md) example | Ready copies match the minimum and the scaler receives load data. |
| A model already serving requests | [Connect its private endpoint](operations/enterprise.md#existing-model-server) | A request in Sandbox reaches that service. |
| One H200 and a model to launch | [Serve Qwen4](operations/qwen4.md) | The gateway streams an answer from the named deployment. |

## Deploy and measure a model

1. Check [model and file support](operations/model-support.md), including [OCR and search](operations/documents.md) and [multi-model inference](operations/multi-model.md).
2. [Approve a recipe](operations/recipes.md), [test the answers](operations/quality.md) and [compare settings](operations/tuning.md).
3. [Choose how requests reach each copy](operations/gateway-routing.md). Review [KV cache routing and LMCache](architecture.md#where-caching-helps) for repeated prompts.
4. [Test under load](operations/load-testing.md), [plan capacity and costs](operations/capacity.md) and [review service targets](operations/enterprise.md#5-agree-on-service-targets).

## Give people access

| Audience | What to set up |
| --- | --- |
| Employees and internal apps | [Roles](product/requirements.md#roles-and-access), [sign-in](operations/auth.md) and [private API keys](operations/enterprise.md#4-approve-deploy-and-verify-a-model) |
| Customers | [Publish models and prices](../plugins/hosted/README.md), [choose invitation-only or public signup](operations/distribution.md#customer-access) and [verify the first charge](operations/distribution.md#verify-the-first-customer-charge) |
| Distributors | [Select models and set limits](operations/distribution.md#set-access-and-limits), then [prepare the OpenRouter handoff](operations/distribution.md#openrouter-handoff) |

## Operate the site

| Task | Guides |
| --- | --- |
| Approve a launch | [First site visit](operations/acceptance.md) · [Site checks](operations/site.md) · [Release verification](operations/verification.md) |
| Handle changes | [Move traffic and set a backup](operations/rollouts.md) · [Recover video jobs](operations/video-jobs.md) · [Upgrade and roll back](operations/platform.md#upgrade-and-rollback) |
| Manage capacity | [Scaling and storage](operations/platform.md) · [Kubernetes settings](operations/kubernetes.md) · [GPU quotas](operations/kubernetes.md#2-set-placement-and-capacity) |
| Protect data | [Security controls](operations/security.md) · [Report a security issue](../SECURITY.md) |
| Automate deployments | [Operator API](../src/orchestration/API.md) · [Compute adapters](../src/orchestration/ADAPTERS.md) |

**Working offline?** Download `InferiaLLM-guide.html` from the [release matching your installation](https://github.com/InferiaAI/InferiaLLM/releases). Open it in a browser and search the guides locally. Links to source files and third-party references require network access.
