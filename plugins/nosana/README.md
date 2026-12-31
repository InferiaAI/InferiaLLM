# Nosana compute plugin

Use this plugin only to rent GPUs through a Nosana account. For machines you own or already rent, [connect a worker](../../apps/worker/README.md). The worker needs no Nosana account or Node.js service.

## Enable on a Compose installation

Add these settings to the site's private `.env`. Keep any other providers already in use.

```dotenv
INFERIA_WITH_NOSANA=1
INFERIA_COMPUTE_PROVIDERS=worker,nosana
```

Run `./setup.sh --build` from the repository root. Check `docker compose exec app inferiallm providers enabled`. The second setting makes the provider available. Building the plugin alone does not start it or rent GPUs. Configure the site's credentials before launching a job. A job may incur charges.

The adapter and its local service are installed together. The service uses the Nosana JavaScript SDK. It listens on loopback, requires the internal service credential for operations and receives a limited set of settings from the controller. Do not publish its port. Production startup does not install dependencies.

## Upgrade or remove

For paid jobs, use beta 2 or later. Beta 1 could overlook a rejected stop request. Check existing rentals in the provider console before upgrading. A pending stop is checked again until the provider confirms it. If the request failed, restore the same account credentials and check the job directly before assuming billing has ended.

The old Compose setting `INFERIA_WITH_DEPIN=1` remains an alias. The new setting takes precedence. No credential or database rename is required. Keep `DEPIN_SIDECAR_PORT` if you changed the local port. Akash provisioning remains unavailable. Check old leases directly with the provider.

Before removing the plugin, stop the jobs and confirm billing has ended with the provider. Remove `nosana` from the enabled list, set `INFERIA_WITH_NOSANA=0` and rebuild. Removing an adapter does not cancel a lease.

## Test from source

Use the [development environment](../../CONTRIBUTING.md) and run the following from the repository root.

```sh
cd plugins/nosana/inferia_nosana/service
npm ci
npm test
```

The optional Python wheel includes the compiled service and its npm lockfile. For a standalone installation, install the matching core and plugin wheels, then run `npm ci --omit=dev` in the installed `inferia_nosana/service` directory while preparing the image. Only Node.js is needed at runtime.
