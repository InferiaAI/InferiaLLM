# Run the control plane on Kubernetes

If InferiaLLM will start and scale the models itself, follow the [fleet instructions](fleet.md) for the image, permissions and network policy. Both options share the private web tier, database and migration process.

Use the [Kustomize example](../../deploy/k8s/control-plane/) with an existing HTTPS vLLM service. The serving site owns GPU scaling and request routing. Inferia authenticates callers, applies policy and forwards traffic. This configuration requires no cloud SDKs, Kubernetes API access from pods or direct worker connections.

| Listener | Default | Reachability |
| --- | --- | --- |
| Unified web | `APP_PORT=8000` | Private gateway → `inferia-web`. Hosts the dashboard, `/api` and `/inf`. |
| Controller HTTP | `HTTP_PORT=8080` | Web → `inferia-orchestration`. Internal management and health. |
| Controller gRPC | `GRPC_PORT=50051` | Private orchestration RPCs. The dispatcher can also use loopback. |

Set these three literals once in [kustomization.yaml](../../deploy/k8s/control-plane/kustomization.yaml). Use distinct unprivileged ports. Kustomize updates Service and container ports. Probes and policies use named ports. Kubernetes expands the matching addresses at process startup. Both Services are ClusterIP. This example creates no Ingress, public listener or DNS record.

## 1. Prepare the site

Use a dedicated `inferia-system` namespace, a cluster with NetworkPolicy enforcement, a working resource metrics API for the HPA, PostgreSQL and Redis with Streams enabled. Arrange backups, restore tests and encrypted transport for private service traffic. The internal HTTP, gRPC and Redis event bus clients use plaintext connections. Use an encrypted network or a compatible service mesh and adapt the policies for it.

Build the unified image from the repository root. Supply a local tag, then promote the tested image through your normal registry process.

```sh
docker build -f deploy/Dockerfile --target unified \
  --build-arg INFERIA_BUILD_PLUGINS=managed-endpoints -t inferiallm:site .
```

Copy the example directory into the site's private configuration repository. Replace `images[].newName` with the registry repository and replace `newTag` with `digest: sha256:…`. Use that same immutable reference for bootstrap, migration and runtime. Adapt these files before applying anything.

- **kustomization.yaml** sets the allowed console origin, Redis host and port, resource budgets and provider selection. The dashboard uses same-origin paths and local login. The web command bypasses the Compose entrypoint, including its dashboard config writer.
- **endpoints.yaml** maps `primary` to the actual serving organization UUID, model identifier and HTTPS origin with no path. The plugin checks `GET /v1/models`. Protect access at the network boundary. For providers that require an upstream bearer credential, follow [gateway routing](gateway-routing.md) for an authenticated external deployment.
- **approved.json** starts with no approved deployments. The controller reads this file from `/etc/inferia/approved.json` using `INFERIA_DEPLOYMENT_RECIPES_FILE`. The same read-only ConfigMap supplies `endpoints.yaml`. The web pods receive neither file. Keep both files free of credentials.
- **network.yaml** allows DNS, labeled PostgreSQL and Redis pods, the serving site's HTTPS address and web-to-controller traffic. Replace `192.0.2.10/32` with the origin's approved addresses. Match the real namespaces, pod labels, backend ports and DNS configuration, including node-local DNS if used. The ingress rule expects a private gateway in `private-ingress`. Add only the source selectors required for monitoring or an approved gateway. Protect the operator dashboard, internal APIs, mirror and metrics from public access. Terminate TLS and limit requests at the gateway. Proxy headers are disabled until exact trusted addresses are configured.

## 2. Bootstrap once and supply credentials

Start with an initialized Inferia database, a working local superadmin and a serving organization. For a new installation, run `inferiallm init` once from a trusted administration host that can reach PostgreSQL. The [bootstrap command](../../src/cli/init.py) needs temporary `PG_ADMIN_USER` and `PG_ADMIN_PASSWORD` with database and role creation privileges, a database-owner `DATABASE_URL`, `SUPERADMIN_EMAIL`, `SUPERADMIN_PASSWORD`, `DEFAULT_ORG_NAME`, `JWT_SECRET_KEY` and `INTERNAL_API_KEY`. Use the same secrets as the service where they overlap. Verify the account and rotate its initial password. Keep administrator credentials out of pods. The migration Job only upgrades an existing schema.

Use the same host and database path in the owner and runtime URLs, for example `postgresql://owner:PASSWORD@db.example.com:5432/site_a?sslmode=verify-full`. Encode special characters in the URL password and mount the trusted database certificate where each process can read it. Leave `INFERIA_DB`, `INFERIA_DB_USER`, `INFERIA_DB_PASSWORD`, `PG_HOST` and `PG_PORT` unset when using the URL alone. These individual settings override the URL during setup and migration.

The web Deployment sets `INFERIA_BOOTSTRAP_MODE=verify`. Each replica checks the built-in roles and the configured local administrator's membership in a read-only PostgreSQL transaction before starting. Missing seed data stops startup. Ordinary requests still need database writes. The active organization can change without granting any new rights. For an SSO-only installation without local recovery, remove the `SUPERADMIN_EMAIL` reference from `web.yaml`, omit both administrator variables and configure [SSO](auth.md#configure-single-sign-on) including dashboard configuration and network access. Verification then requires the roles and an existing organization.

If startup fails, check the selected database, migration version, configured email and existing memberships. Restore revoked access only after confirming who should administer the site. To finish an incomplete first seed on a migrated database, run `python -m api_gateway.bootstrap_db` once on the trusted host using the same release, database owner and application settings. Keep `--reset` off because it drops tables. The default standalone mode, `initialize`, performs the same role and account seeding at gateway startup. It preserves custom grants and refuses to assign an existing user to a tenant or to replace the owner when the configured email changes.

Provision these Kubernetes Secrets in `inferia-system` from your secret store. The example uses separate database credentials for schema changes. Grant the runtime role access to the database, schema, application tables and sequences including future objects created by the migration owner. It needs no role or database creation privileges.

| Secret | Required keys |
| --- | --- |
| `inferia-shared` | `DATABASE_URL` for runtime, `REDIS_PASSWORD`, `INTERNAL_API_KEY`, `SECRET_ENCRYPTION_KEY` |
| `inferia-web` | `SUPERADMIN_EMAIL` matching the existing account, `JWT_SECRET_KEY`, `LOG_ENCRYPTION_KEY`. Optionally add `INSIGHTS_DATABASE_URL` for aggregate reports. |
| `inferia-orchestration` | `INFERIA_WORKER_JWT_SECRET` for the controller's token signer |
| `inferia-migrate` | `DATABASE_URL` for the schema owner, available to the one-off Job only |

Use `postgresql://USER:PASSWORD@postgres.inferia-data.svc.cluster.local:5432/inferia` with an explicit port, simple SQL identifiers and URL-safe passwords. The migration command rebuilds this URL from its components. Keep TLS requirements enforced by infrastructure. Use independent random 32-byte hex values for each signing key, the internal key and the log key. Use a Fernet key for `SECRET_ENCRYPTION_KEY`. Preserve encryption keys during upgrades. The [Compose guide](containers.md) covers a single-host alternative.

For a [reporting replica](platform.md#isolate-dashboard-queries), allow web egress to that service only and budget up to 14 additional reader connections for seven web processes including rollout surge. Keep both databases private. The optional URL must point to the same site's replicated schema. For an installation without a reader omit that key.

For an initial install with private files, put the keys from each row into a separate owner-readable file outside the repository. Use one unquoted `KEY=value` per line. With the namespace already created and `SECRET_DIR` pointing to that directory, load each file once.

```bash
for secret in inferia-shared inferia-web inferia-orchestration inferia-migrate; do
  kubectl -n inferia-system create secret generic "$secret" \
    --from-env-file="${SECRET_DIR:?set SECRET_DIR}/$secret.env" || exit 1
done
```

## 3. Migrate and deploy

Check the kubectl context and set `SITE` to the configured directory and `IMAGE` to the full digest reference. Render and inspect locally first. The migration Job is separate so an unsuccessful migration can stop the rollout.

```bash
set -euo pipefail
: "${SITE:?set SITE}" "${IMAGE:?set IMAGE}"
ns=inferia-system
kubectl kustomize "$SITE" | kubeconform -strict -summary -kubernetes-version 1.33.0
kubectl -n "$ns" apply -f "$SITE/network.yaml"
job=$(kubectl set image --local -f "$SITE/migrate.yaml" migrate="$IMAGE" -o yaml \
  | kubectl -n "$ns" create -f - -o name)
kubectl -n "$ns" wait --for=condition=complete "$job" --timeout=16m
kubectl apply -k "$SITE"
kubectl -n "$ns" rollout status deployment/inferia-orchestration --timeout=4m
kubectl -n "$ns" rollout status deployment/inferia-web --timeout=5m
kubectl -n "$ns" get pods,hpa,pdb,svc
```

Use schemas matching your cluster. On migration failure, inspect `kubectl -n "$ns" logs "$job"` before retrying. For upgrades, [back up and drain writes](platform.md#upgrade-and-rollback) before migrations or network changes. Plan a maintenance window. During controller restarts, deployments and worker management can be interrupted. The web readiness probe checks serving dependencies separately. Keep one controller with the Recreate strategy. Failover requires separate testing. Secret changes require a deliberate pod restart. ConfigMap changes generate new names and trigger rollouts.

## 4. Admit traffic

Use a private port-forward. Check `/livez` for process health, `/servingz` for PostgreSQL and Redis, and `/readyz` for those dependencies plus controller HTTP health. Kubernetes routes web traffic using `/servingz`. Check model availability separately. The local outage test covers a previously deployed managed endpoint. Verify two ready web pods and a functioning metrics pipeline.

1. In the serving organization, create a `managed` pool. Set **Resource ID** to `primary`, the key in the endpoint catalog. The dashboard sends that ID as both `provider_pool_id` and `allowed_gpu_types[0]` in the [operator API](../../src/orchestration/API.md). The provider manages the hardware.
2. Save the returned Inferia `pool_id`. In the console, **New deployment → Deploy a recipe** also shows **Copy pool ID** for a pool with no approved recipes.
3. In the private site directory, replace the empty `approved.json` with a reviewed [recipe catalog](recipes.md). Substitute the pool UUID, exact model ID from `endpoints.yaml`, release identifier and measured GPU allocation. The serving site owns the release and scaling. An endpoint revision records what the site approved. Verify the actual upstream version independently.

```json
{
  "version": 1,
  "recipes": [{
    "id": "support-chat",
    "name": "Support chat",
    "pool_id": "<pool_uuid>",
    "provider": "managed",
    "source": "endpoint",
    "engine": "vllm",
    "model": "<served_model_id>",
    "revision": "release-1",
    "gpu_per_replica": 1
  }]
}
```

Revalidate and apply the site directory as above. A change to the sites ConfigMap restarts the single controller and can interrupt management operations. Plan a maintenance window for subsequent approvals. The web pod template stays unchanged. Wait for both Deployments to become ready. Select the pool and recipe, review the settings and name the deployment. Test `POST /inf/v1/chat/completions` with a scoped key in both response modes. Verify that a different organization cannot use the binding.

The HPA targets 65% CPU across two to six web pods. CPU can stay low during long streams. Monitor queueing, rejected requests and time to first token at `/inf/metrics`. The sample allows 16 in-flight requests per deployment per web process, or 112 across six pods plus one rollout surge. Draining pods may still hold work. Tune these bounds to the serving site's measured capacity. Reserve at least 72 pooled PostgreSQL connections for that rollout (seven times eight plus sixteen) and additional headroom for draining clients, direct queries and administration. Rehearse pod eviction, failed dependencies, stream draining and [rollback](platform.md#upgrade-and-rollback) before enabling live traffic.

## 5. Drain one web pod for maintenance

The example sets `INFERIA_MAINTENANCE_FILE=/tmp/inferia-maintenance` on the web Deployment. Creating this local marker stops the pod from accepting new work. Removing it allows normal readiness checks to resume. There is no HTTP toggle. Restrict pod execution and write access to the marker to trusted operators.

Confirm another replica is ready and has capacity for the traffic. Set `POD` to the name of one running web pod from the first command, then drain it.

```sh
kubectl -n inferia-system get pods -l app.kubernetes.io/name=inferia-web
kubectl -n inferia-system exec "${POD:?select a web pod}" -c web -- \
  sh -ec 'touch "$INFERIA_MAINTENANCE_FILE"'
kubectl -n inferia-system wait --for=condition=Ready=false "pod/$POD" --timeout=60s
```

The pod returns HTTP 503 on `/servingz`, `/readyz` and on new inference, dashboard, management and mirror requests, with `Retry-After: 30`. New WebSocket handshakes are declined. Existing connections and streams can finish. Liveness, component health, `/inf/metrics` and authenticated internal callbacks for request context, quota, accounting and audit remain available.

Readiness can change before active work finishes. Check the selected pod's `inferia_upstream_in_flight_requests` and `inferia_accounting_pending` metrics, outstanding WebSockets and client completion logs before stopping it. Long-running streams can still exceed the shutdown budget. The termination hook creates the marker and waits ten seconds before SIGTERM. Uvicorn then allows up to 90 seconds for active requests inside the pod's 120-second termination budget.

To put the same running pod back into service, clear the marker and verify readiness.

```sh
kubectl -n inferia-system exec "${POD:?select a web pod}" -c web -- \
  sh -ec 'rm -f -- "$INFERIA_MAINTENANCE_FILE"'
kubectl -n inferia-system wait --for=condition=Ready "pod/$POD" --timeout=60s
```

The marker applies to one web container. The startup hook clears stale markers on restart. New HPA replicas also start without a marker. For a site-wide maintenance window, pause new traffic at the private ingress, drain each replica and coordinate background writes and the controller separately before migrating.

Outside this example, the unified web process disables the gate unless you set `INFERIA_MAINTENANCE_FILE` before startup. Choose an absolute path in an existing writable directory on a local filesystem. Keep the path dedicated to this purpose. The process checks for the marker once at admission and never reads its contents.
