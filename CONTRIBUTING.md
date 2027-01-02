# Working on InferiaLLM

Use uv 0.13.8, Python 3.12, Node.js 22.18 or later in the 22 series, the Go version in [go.mod](apps/worker/go.mod) and a disposable PostgreSQL instance. Run from the repository root.

```sh
uv sync --locked --extra dev --all-packages
. .venv/bin/activate
(cd apps/dashboard && npm ci && npm test && npm run build)
(cd apps/worker && go vet ./... && go test -race ./...)
```

The test suite uses the development SDKs and all three optional plugins. Use `uv sync --locked --no-default-groups` for just the core. Follow [the security policy](SECURITY.md) for updates and reviews. For the optional [Nosana service](plugins/nosana/README.md#test-from-source), run its npm tests separately. For a local dashboard after building it, set `INFERIA_DASHBOARD_DIR` to the absolute path of `apps/dashboard/dist`.

## Check the operator guide

After `npm ci` in `apps/dashboard`, run `node apps/dashboard/guide/build.mjs` from the repository root. Open `dist/InferiaLLM-guide.html` in a browser. The build checks local links, renders the Markdown with the existing dashboard dependencies and embeds the diagrams. Add new operations pages to the navigation in [build.mjs](apps/dashboard/guide/build.mjs).

## Run database tests

Use **only a disposable test database**. The test account needs permission to create temporary databases for upgrade tests. Set `TEST_DATABASE_URL`, `POSTGRES_DSN`, `INFERIA_TEST_DATABASE_URL` and `DATABASE_URL` to that database. Also match the `POSTGRES_*` variables shown in [CI](.github/workflows/test.yml). Provision a second disposable database named `inferia_hosted_test` for the optional sales tests and set `INFERIA_HOSTED_TEST_DSN` to its URL.

```sh
python scripts/load_test_schema.py
python -m pytest src/tests -q
python -m pytest plugins/managed-endpoints/tests plugins/hosted/tests -q
git diff --check
```

Run the [simulator lab](docs/operations/simulation.md) for request-path changes. For a new integration, include its install and removal steps, authorization and failure tests, and an example without secrets. A change to the worker protocol needs both Python and Go coverage. Keep runtime dependencies optional when only one provider needs them.

Report reproducible failures with versions, steps, observed results and redacted logs. Never attach keys, prompts or production environment files. Contributions use the [Apache 2.0 license](LICENSE).
