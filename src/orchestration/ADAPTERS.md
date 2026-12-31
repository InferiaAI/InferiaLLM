# Connecting compute

The operator chooses the enabled providers with `INFERIA_COMPUTE_PROVIDERS`. The default is `worker`. Run `inferiallm providers enabled` in the application's environment to inspect the resulting catalog. The dashboard uses the same catalog. Restart all processes when changing the installed set.

## Use your own hosts

A host can come from any cloud, a bare-metal rack or an external provisioning system. Run the [worker](../../apps/worker/README.md) on the host. Optional site names give different teams recognizable choices without a cloud SDK.

```yaml
# /etc/inferia/sites.yaml
eu-west: Frankfurt GPU room
private-east: Private cloud, east
```

```sh
export INFERIA_WORKER_SITES_FILE=/etc/inferia/sites.yaml
export INFERIA_COMPUTE_PROVIDERS=worker,eu-west,private-east
inferiallm providers enabled
```

Only selected names are enabled. A site uses the worker protocol. It cannot create or delete machines in the underlying cloud. Set a routing boundary using separate pools, credentials and networks. Site labels alone do not grant access. Register capacity before deploying. The built-in `worker` retains the historical database alias `on_prem`.

## Use a provider plugin

A package registers its adapter under `inferia.compute`. An adapter that needs a separate process can supply a [companion](provisioning/engine/base.py) with its own checks, build, listener ports and start function. The supervisor starts helpers only for enabled providers, checks for port conflicts and stops all processes if a required service exits. Ordinary worker sites need no helper. The [Nosana plugin](../../plugins/nosana/README.md) shows how to keep a provider SDK out of the default installation.

## Attach a model service

Use the separately packaged [managed adapter](../../plugins/managed-endpoints) for an existing vLLM-compatible service. The upstream operator owns placement, autoscaling and destruction. Run these commands from the repository root in an environment with InferiaLLM installed.

```sh
python -m pip install ./plugins/managed-endpoints
export INFERIA_ENDPOINTS_FILE=/etc/inferia/endpoints.yaml
export INFERIA_COMPUTE_PROVIDERS=worker,managed
inferiallm providers enabled
```

```yaml
version: 1
endpoints:
  rack-1:
    organization: replace-with-the-organization-id
    model: example-org/served-model
    origin: https://router.example.org
```

Mount the file read-only. Use an HTTPS origin without a path, query, user or password. Only local testing allows loopback HTTP. For a private host, also configure `UPSTREAM_ALLOWED_INTERNAL_HOSTS` narrowly. Network policy must protect the upstream and permit only trusted gateways. If the upstream requires its own bearer token, use the [external OpenAI-compatible route](../../docs/operations/gateway-routing.md) instead.

In the managed pool form use `rack-1` as the resource ID, supply the GPU type and choose the GPUs per node. The API stores the ID in `provider_pool_id`. Deploy with the exact upstream model ID and engine `vllm`. The adapter checks ownership and `GET /v1/models`. Removing the binding leaves the operator's shared service running. Keep the origin and ownership stable while deployed. Drain and rebind to change them.

## Provision inside Kubernetes

Install `.[k8s]` and enable `worker,k8s`. Follow the [cluster guide](../../docs/operations/kubernetes.md) to configure one operator-owned context, a GPU quota and scaling targets. Use the same integration for managed and on-premises clusters.

## Write an infrastructure plugin

Only custom lifecycle operations require code. Keep the code and vendor libraries in a separate package. Declare a Python entry point like the [managed example](../../plugins/managed-endpoints/pyproject.toml).

```toml
[project.entry-points."inferia.compute"]
example = "my_compute:Adapter"
```

1. Subclass [ProviderAdapter](provisioning/engine/base.py). Set its display name, description, adapter type, capabilities, pool mode and credential mode. Keep imports and constructors free of network operations.
2. For `direct` mode implement discovery, provision, readiness, deprovision and log methods. Treat configuration as untrusted. Use the supplied deployment ID as an idempotency key and the authoritative organization and model for access checks. Do not expose secret material in inventory or logs.
3. Return a stable provider instance ID. Make cleanup safe to repeat, including after partial provisioning. Test cancellation, timeouts, repeated deletion and ownership checks.
4. Install the wheel on every control-plane replica. Enable its ID explicitly and confirm it in the dashboard. IDs begin with a lowercase letter and use up to 63 lowercase letters, digits, hyphens or underscores. Duplicates, unknown names and collisions are errors.
5. Drain and delete managed resources **before** disabling a provider. Removing a wheel cannot stop a billed machine.

The legacy AWS reconciler and legacy sidecars remain opt-in compatibility paths. Their credential forms and cleanup logic are provider-specific. The generic worker and managed service paths require neither. Existing GCP and Azure pool integrations should be treated as externally provisioned worker capacity in the deployment flow. No SkyPilot process is required.
