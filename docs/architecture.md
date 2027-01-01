# Architecture

**Connect.** Administrators register a worker on each dedicated server, delegate placement to a Kubernetes namespace, or connect an existing model endpoint. Each site keeps its own credentials. A pool groups capacity. It does not reserve a GPU.

**Deploy.** The controller checks a recipe against the pool and runs the approved version. On dedicated hosts the worker owns the containers. On Kubernetes the controller creates the workload, private service and optional scaling rules. An existing endpoint stays under its owner's control.

**Serve.** Applications use a deployment key. An optional customer API checks account credit and maps a published model to its private deployment. The gateway handles streams, access and usage. Closing the console leaves the services running.

```mermaid
flowchart LR
    Admin[Operator dashboard] --> API[Access and deployments]
    API --> Controller[Orchestration]
    Controller --> Workers[GPU workers]
    Controller --> K8s[Kubernetes and KEDA]
    Team[Private clients] --> Gate[Inference gateway]
    Retail[Customers and distributors] --> Hosted[Optional portal and ledger]
    Hosted --> Gate
    Gate --> Workers
    Gate --> K8s
    Gate --> Existing[Existing inference router]
    API --> DB[(PostgreSQL)]
    Hosted --> DB
    Gate --> DB
    Gate --> Cache[(Redis)]
    Controller --> DB
```

The dashboard and gateway share one web process. A separate orchestration process runs deployments and keeps worker connections open. Once a model is ready, requests go from the gateway to the selected endpoint. Cloud setup stays outside that request path.

| Directory | Responsibility |
| --- | --- |
| [apps/dashboard](../apps/dashboard) · [apps/worker](../apps/worker) | Operator interface and Go agent for dedicated hosts |
| [src/api_gateway](../src/api_gateway) · [src/inference](../src/inference) | Identity, permissions, model access, streaming and usage |
| [src/orchestration](../src/orchestration) · [src/providers](../src/providers) | Pool inventory, placement, engine recipes and optional infrastructure integrations |
| [plugins](../plugins) | Independently installable managed endpoints and hosted sales |
| [deploy](../deploy) · [scripts/smoke](../scripts/smoke) | Packaging, cluster examples and repeatable checks |
| [src/infra/schema](../src/infra/schema) · [src/tests](../src/tests) | Database upgrades and regression tests |

## Site boundaries

A site can build the dashboard, API, controller, worker and optional sales portal from this repository. Local authentication needs no external identity server. Operators supply the compute, model weights and inference engine images. Connect a separate identity provider or a managed model endpoint only when the site requires it.

[Integrate compute](../src/orchestration/ADAPTERS.md) · [Placement and scaling](operations/platform.md) · [Request routing](operations/gateway-routing.md) · [Access control](operations/auth.md)
