# Private ingress for InferiaLLM

**[nginx.conf](nginx.conf) is for private access only.** It forwards the unified web service, including operator, worker and internal routes. Restrict inbound access to trusted networks before enabling it. Keep the controller, databases and engine listeners off public networks.

For customers and distributors, use a separate HTTPS origin. Deny every request by default and allow only the exact methods and paths in the [hosted access guide](../docs/operations/distribution.md#prepare-the-service). A blanket `/api/hosted/` rule would also publish credit administration. Keep the operator console, all other APIs, health checks, model mirrors and metrics private.

## Route private traffic

The [Compose stack](../docs/operations/containers.md) publishes the web listener on `127.0.0.1:8000` by default. A host proxy can use that address. A proxy on the same Compose network can reach `app:8000`. If you change `APP_PORT`, update the proxy upstream explicitly. The static nginx configuration does not interpolate environment variables. Kubernetes operators can use the private [web Service](../docs/operations/control-plane.md).

Preserve the original path. Use the same private HTTPS origin for the dashboard, API calls and sign-in redirects. Limit routes to the audiences that need them.

| Paths | Traffic |
| --- | --- |
| `/`, `/dashboard/*`, `/auth/*`, `/config.js`, assets | Dashboard and [single sign-on](../docs/operations/auth.md) |
| `/api/auth/*`, `/api/management/*`, `/api/admin/*`, `/api/v1/*` | [Operator API](../src/orchestration/API.md), including privileged worker operations |
| `/api/v1/workers/register`, `/api/v1/workers/channel` | Worker enrollment and persistent WebSocket |
| `/api/hf/*`, `/v2/*` | Model mirrors. The OCI registry requires `/v2/` at the root. |
| `/inf/v1/*` | Application inference using scoped keys. Stream responses without buffering. |
| `/livez`, `/readyz`, `/inf/metrics` | Private probes and monitoring |

Replace the private hostname, upstream, certificate and key paths in the example. Validate the configuration with `nginx -t` inside its target environment. Bind only to a private interface or loopback and restrict the source networks. Keep TLS verification enabled. Use protected transport between the proxy and app.

For a single private origin use the following values, replacing the example hostname. Workers must resolve and reach the address. Configure the mirror only when serving model files.

```dotenv
ALLOWED_ORIGINS=https://console.example.com
DASHBOARD_API_GATEWAY_URL=/api
DASHBOARD_INFERENCE_URL=/inf
INFERIA_CONTROL_PLANE_EXTERNAL_URL=https://console.example.com/api
INFERIA_MODEL_MIRROR_BASE=https://console.example.com/api
```

- Overwrite client-supplied forwarding headers at the trusted edge. Set `FORWARDED_ALLOW_IPS` to the exact trusted proxy addresses seen by the unified process. Leave it empty in Compose without a proxy. Never trust every source. The Kubernetes example explicitly disables proxy headers.
- Enable WebSocket upgrades for worker control, logs and shells. Disable response buffering for streamed tokens and large downloads. Bound upload sizes, concurrent connections and idle timeouts for the workloads you accept.
- Keep credentials, cookies, WebSocket protocols, query strings and request bodies out of logs. Disable shared response caching for authentication, administration and inference.

## Verify before admitting traffic

1. From the private network, check `GET /livez` and `GET /readyz` for HTTP 200. Open the dashboard, sign in and confirm the organization. Ensure the dashboard receives the expected public configuration at `/config.js`.
2. If using workers, enroll one test host and confirm it stays connected. Check an authorized log stream. If using the mirror, verify an authenticated model pull.
3. Use a scoped key to test an ordinary and a streamed request through `POST /inf/v1/chat/completions`. Verify text arrives before completion. Repeat after a proxy reload.
4. From outside the operator network, verify the console, management routes, hosted administration, mirrors and metrics remain unreachable. On the separate customer origin, confirm an unauthenticated model request is denied and an approved hosted key only sees its published models.
