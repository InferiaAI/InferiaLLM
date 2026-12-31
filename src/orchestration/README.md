# Orchestration

This process owns compute inventory and deployment state. The [web process](../unified_web/app.py) handles client traffic. See the [request and placement walkthrough](../../docs/operations/platform.md).

## Follow a deployment

1. [The API](models/model_deployment/deployment_server.py) checks ownership, validates the selected provider and writes the requested configuration.
2. [Placement](models/model_deployment/pool_placer.py) reserves capacity inside a PostgreSQL transaction. A deployment can use a ready worker, wait for a host or start provisioning. A full capped pool returns a capacity error.
3. [The worker controller](workers/worker_controller) talks to the [Go agent](../../apps/worker). For service-backed pools, [direct provisioning](models/model_deployment/direct_provision.py) calls the installed adapter. Cloud provisioning is separate from loading a model.
4. The gateway resolves the deployed endpoint from persisted state. It can continue serving an already reachable model without asking a cloud API for each token.

## Change one component

| Change | Start here |
| --- | --- |
| Connect an existing rack, cloud or router | [Provider setup](ADAPTERS.md) |
| Change how Kubernetes starts an engine | [Engine recipes](recipes/engines.yaml) and [the cluster profile](../../deploy/k8s/vllm-profile.yaml) |
| Change how a dedicated host runs a model | [Worker recipes](../../apps/worker/internal/runtime/recipes) and [the protocol](workers/worker_controller/protocol.py) |
| Change capacity or overload behavior | [Cluster guide](../../docs/operations/kubernetes.md) and [gateway guide](../../docs/operations/gateway-routing.md) |

Run `inferiallm providers enabled` to check the installed compute catalog. Files in `INFERIA_RECIPES_DIR` are read in filename order. An entry replaces the entire named engine, including profiles. An invalid override stops startup. An unknown engine keeps the historical fallback, so verify the requested profile before deployment. Restart after changing recipes. The Go worker has a separate image allowlist and must be rebuilt when its recipes change.
