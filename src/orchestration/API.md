# Operator API

Use the private HTTPS origin of the [unified web service](../unified_web/app.py). Local development defaults to `http://127.0.0.1:8000` with the port set by `APP_PORT`. Keep the controller's HTTP and gRPC listeners private. Operators use the gateway for authentication, permissions and organization scope.

Check `GET /livez` for process health and `GET /readyz` before sending traffic. A 503 on readiness can indicate maintenance or an unavailable dependency. Test each model separately.

## Open a session

For local access, send JSON fields `username` (email) and `password` to `POST /api/auth/login`. If the server returns 403 with `TOTP_REQUIRED`, submit again with `totp_code`. For single sign-on, use the [dashboard sign-in flow](../../docs/operations/auth.md).

Send `Authorization: Bearer <access_token>` on operator requests. Check `GET /api/auth/me` for the active `org_id` and `GET /api/auth/permissions` for access. The gateway supplies the organization. An owner ID in a URL or request body cannot switch tenants.

## Find capacity

Paths in this table are relative to **`/api/v1`**. Reads require `deployment:list`. Pool creation, worker enrollment and deployment creation require `deployment:create`. Use the [adapter guide](ADAPTERS.md) to enable a site before creating its pool.

| Method and path | Purpose |
| --- | --- |
| `GET /inventory/providers` | Read enabled provider IDs, modes and capabilities. |
| `GET /deployment/provider/resources` | Filter discovery with `provider`. Check for partial errors when querying all providers. |
| `POST /deployment/createpool` | Register a pool and save the returned `pool_id`. Creation records metadata. Provisioning happens at deployment time. |
| `GET /deployment/listPools/{owner_id}` | Pass the active organization ID. Search with `q` and page through `pools` using `limit`, `offset` and the returned `total`. |
| `GET /deployment/pool/{pool_id}` | Check provider, lifecycle, GPU constraints and node cap. |
| `GET /nodes/?pool_id={pool_id}` | List inventory for one pool. Omit the ID for all visible pools. Add `labels=key=value` to filter by label. |
| `POST /admin/workers/tokens` | For [worker pools](../../apps/worker/README.md), send `pool_id` and optionally `ttl_hours` from 1 to 24. Set `same_host: true` only when the worker shares the platform's Docker Compose host. This joins the private network without publishing a worker port. Treat the full response as secret. |
| `GET /admin/workers/pool/{pool_id}` | Check connected workers and available capacity. |

## Deploy and verify

The [GPU-free lab](../../docs/operations/simulation.md#existing-private-lab) uses an existing service. Configure the managed endpoint catalog first. In the following request, replace the organization ID and save the returned pool UUID. The managed adapter looks up `provider_pool_id` in that catalog. Direct pools also require a nonempty `allowed_gpu_types` list.

`POST /api/v1/deployment/createpool`

```json
{
  "pool_name": "lab-model", "owner_type": "organization", "owner_id": "<org_id>",
  "provider": "managed", "provider_pool_id": "rack-1", "allowed_gpu_types": ["rack-1"],
  "gpu_count": 1, "max_nodes": 1, "is_dedicated": true,
  "max_cost_per_hour": 0, "scheduling_policy_json": "{}"
}
```

An infrastructure administrator publishes a [recipe](../../docs/operations/recipes.md) for that pool. For the lab, use recipe ID `echo`, provider `managed`, source `endpoint`, engine `vllm`, model `lab-model`, revision `sim-1` and one GPU per replica.

Call `GET /api/v1/deployment/recipes?pool_id=<pool_id>`. Review a matching entry from `recipes`. If the list is empty, check the pool UUID, provider, GPU count and catalog. Submit only the pool UUID, reviewed `id` and `digest`, and a unique deployment name. Use up to 63 lowercase letters and digits with optional internal hyphens.

`POST /api/v1/deployment/deploy-recipe`

```json
{
  "pool_id": "<pool_id>", "recipe_id": "echo",
  "digest": "<digest_from_reviewed_recipe>", "model_name": "lab-model"
}
```

The controller rechecks the selected recipe and supplies the model, engine and resource settings. A changed recipe or duplicate active name can return 409. Refresh the list and review the current version before retrying. A 422 can indicate invalid input or failed model checks. A 503 can indicate a catalog, adapter or capacity problem.

1. Save `deployment_id`. Poll `GET /api/v1/deployment/status/{deployment_id}` until `RUNNING` with a bounded timeout. On failure, check `GET /api/v1/deployment/logs/{deployment_id}/persisted` for a captured snapshot. After a timeout, reconcile the deployment list before retrying creation.
2. With `api_key:create`, send `name` and `deployment_id` to `POST /api/management/api-keys`. Save the returned `id` and one-time `secret_key` securely.
3. Use the scoped key as the bearer credential for `POST /inf/v1/chat/completions`. Set `model` to the deployment's `model_name`. The engine receives `inference_model`. Test ordinary and streamed responses.

The [disposable lab](../../scripts/smoke/lab.py) calls the [simulator helper](../../scripts/smoke/simulator.py) with a temporary recipe file. It verifies rejection of an incorrect digest and compares `configuration.approved_recipe` with the reviewed entry.

## Other deployment paths

For a separately operated [external service](../../docs/operations/gateway-routing.md), `POST /api/v1/deployment/deploy` accepts `workload_type=external` without a pool. This registers an endpoint. Confirm serving with an actual request. Restrict outbound network access independently of recipe approval.

Raw pool launches through that route are for legacy installations with `INFERIA_DEPLOYMENT_RECIPES_FILE` unset. With a configured file, an empty catalog authorizes no pool launches. A superadmin can inspect shared copies under **Administration → Model cache**. The [cache API](models/model_cache/api.py) retains separate permissions for listing, staging and removal. A cached file grants no launch approval.

## Change or retire a deployment

| Method and path | Operation |
| --- | --- |
| `GET /api/v1/deployment/deployments` | List deployments across the active organization. Pass `pool_id=<UUID>` to filter both rows and total to one pool. Both this and the pool list default to `limit=100` with a maximum of 500 and a zero-based `offset`. |
| `PATCH /api/v1/deployment/update/{deployment_id}` | Use `deployment:update` for external or legacy deployments. Configured pool recipes require a new deployment to change settings. |
| `POST /api/v1/deployment/terminate` | Stop a deployment with `deployment:update`. Send `deployment_id` in the JSON body. |
| `POST /api/v1/deployment/start` | Resume with the same body and permission. Check status and test serving again. |
| `DELETE /api/management/api-keys/{key_id}` | Revoke the key with `api_key:revoke`. Verify denial across replicas after cache expiry. |
| `DELETE /api/v1/deployment/delete/{deployment_id}` | Permanently remove a stopped deployment with `deployment:delete`. |
| `DELETE /api/v1/deployment/pool/{pool_id}` | **Destructive**. Removes the pool's deployments and can tear down provisioned resources. Requires `deployment:delete`. Confirm cleanup at the provider before disabling its adapter. |

See [gateway permissions](../api_gateway/gateway/proxy_routes.py), [request schemas and handlers](models/model_deployment/deployment_server.py) and [key management](../api_gateway/management/api_keys.py) for the implementation.
