# InferiaLLM dashboard

Use the dashboard to attach GPU hosts, select compute providers, launch models, and manage API keys and access. The packaged application serves it at the root of the [unified server](../../README.md).

## Run locally

Start the InferiaLLM backend on port 8000. Use Node.js 22.18 or later in the 22.x series, or a newer supported release. From the repository root, run

```sh
cd apps/dashboard
npm ci
npm run dev
```

Open the URL Vite prints, normally `http://localhost:5173`. Vite proxies `/api`, including worker WebSockets, and `/inf` to the local backend. The browser never needs direct access to the orchestration service.

For a different API base or sign-in method, copy [`.env.sample`](.env.sample) to `.env.local` and restart Vite. During deployment, runtime settings in `/config.js` take precedence over build-time settings. Keep secrets out of both files. Everything sent to a browser is visible to the user.

| Setting at build time | Setting used by the packaged server | Default |
| --- | --- | --- |
| `VITE_API_GATEWAY_URL` | `DASHBOARD_API_GATEWAY_URL` | `/api` |
| `VITE_INFERENCE_URL` | `DASHBOARD_INFERENCE_URL` | `/inf` |
| `VITE_AUTH_PROVIDER` | `AUTH_PROVIDER` | `local` |
| `VITE_EXTERNAL_AUTH_URL` | `EXTERNAL_AUTH_URL` | Unset |

## Interface

**Overview** shows actual requests, response times, token counts and recent deployments. **Setup guide** links to the next steps available to the signed-in operator. The [customer portal](../../docs/operations/distribution.md) has separate accounts and lives in the optional hosted plugin.

Use the [shadcn configuration](components.json) and the local [button](src/components/ui/button.tsx) and [input](src/components/ui/input.tsx) for new controls. Keep surfaces neutral, corners square and statuses labeled in words. Check both themes and narrow screens. Keep provider secrets outside browser configuration.

## Connect compute

1. The operator installs adapters and sets `INFERIA_COMPUTE_PROVIDERS` on the server. The default is `worker`. Restart the backend after a change.
2. Open **Administration → Integrations → Compute providers** to check enabled adapters. For dashboard-managed credentials, only the superadmin can update the account. Operator-managed plugins keep their credentials outside the dashboard.
3. Choose **New pool** on the provider. For a self-hosted pool, open **Workers** and issue one registration token per host. For **Managed endpoints**, enter the **Resource ID** from the operator’s catalog and give the pool a name. Other plugins can discover resources or ask for their own identifiers.
4. Open **Deployments → New Deployment**. Select a pool and an [approved recipe](../../docs/operations/recipes.md), review its settings, name it and deploy. Use **Connect endpoint** for an existing model service.

The dashboard reads the provider catalog from `GET /api/v1/inventory/providers`. The [catalog hook](src/hooks/useComputeProviders.ts) selects the form from `pool_mode` and `credential_mode`. A direct, operator-managed adapter can use this contract without shipping frontend code. The [pool request builder](src/pages/Compute/poolRequest.ts) maps those selections to the control-plane API. If discovery fails, the dashboard offers a retry and keeps the provider list closed.

## Verify and package

```sh
npm test
npm run build
```

The build runs TypeScript checks before writing the production assets to `dist/`. Publish the complete directory, including route chunks in `assets/`. Keep the previous chunks available while older browser sessions drain. For a standalone type check, run `npm run typecheck`.


## Add an existing GPU host

Create a worker pool, then open **Workers → Add worker**. Set the optional region and maximum number of nodes when creating the pool. Save the generated `.env` and `compose.yaml` on a dedicated, trusted host with Docker Compose and the GPU container runtime installed. The worker needs access to the Docker socket. Protect `.env` as a secret, check both network addresses, and [build the local worker](../worker/README.md#connect-a-gpu-host) from the root of this repository. Run `docker compose up -d` in the directory containing the setup files. A configured registry can supply a matching release image instead.

Only superadmins with the relevant permissions can inspect or remove copies from **Model cache**. Deletion affects all organizations. The deployment screen never searches a public model catalog.
