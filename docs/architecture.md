# Architecture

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
