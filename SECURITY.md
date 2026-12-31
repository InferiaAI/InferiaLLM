# Security and release policy

## Report a problem

Use [GitHub private reporting](https://github.com/InferiaAI/InferiaLLM/security/advisories/new) if enabled. Otherwise ask the maintainers for a private contact without describing the issue publicly. Include the affected release or commit, component, deployment mode and impact. Use synthetic data and redact access keys, customer identifiers, prompts and environment files. If credentials might be exposed, notify your operator and revoke them promptly.

## What this checkout enforces

- Python deployments built with [the Dockerfile](deploy/Dockerfile) use the workspace [lock](uv.lock), including the selected provider extras, local plugins and the tools used to build the packages. The runtime omits development tools. Use `uv sync --locked` in a source checkout. A standalone `pip install` can select other compatible releases.
- Both Node applications pin direct versions and use `npm ci`. The Go worker has its own module graph and checksums. The supplied Compose images and application base images use registry digests. Model images, weights, GPU drivers, cluster add-ons and optional cloud binaries remain site responsibilities. Verify their source, digest, license and advisories before installation.
- [Dependency checks](.github/workflows/security.yml) run through the test workflow and weekly. They check Python and Node advisory feeds, verify Go modules, run `govulncheck` and build and scan container images. The image gate rejects fixable high and critical findings. Inspect all findings, including those without a patch. A passing check does not mean the image is free of vulnerabilities.
- [Automated update proposals](.github/dependabot.yml) run weekly. Review changes to dependencies, install scripts, transitive permissions and licenses. Rebuild and run the affected suites before merging. Do not auto-merge a major release or ignore a failing advisory check.
- The release workflows use commit-pinned actions. Review any workflow or publishing credential change with a second maintainer. Protect the release environment, default branch and tags at the repository host. Require checks and independent review. Local files cannot turn those repository settings on.

## Reproduce the dependency checks

From a clean checkout, use Python 3.12, uv 0.13.8, Node 22.18 or newer in the 22 series and the Go version in [the worker module](apps/worker/go.mod). Audit commands contact advisory services with package names and versions.

```sh
uv lock --check
uv audit --locked
uv audit --locked --project plugins/hosted
uv audit --locked --project plugins/managed-endpoints
(cd apps/dashboard && npm ci --ignore-scripts && npm audit)
(cd src/orchestration/services/depin-sidecar && npm ci --ignore-scripts && npm audit)
(cd apps/worker && go mod verify && go run golang.org/x/vuln/cmd/govulncheck@v1.11.0 ./...)
```

Update individual Python packages with `uv lock --upgrade-package NAME`. Commit the reviewed lock change alongside any required code or manifest update. Run [the tests](CONTRIBUTING.md). Capture the commit, lock hashes, scanner versions, results and final deployed image digests in the release record. Track any approved exception with an owner, impact analysis, compensating control and expiry date. Recheck on new advisories and after each deployment.

## Operating safely

Start with [the deployment and evidence guide](docs/operations/security.md). Restrict the administrator network before creating accounts. Keep the customer interface disabled until public routes, funding, anti-abuse controls and account recovery have been tested separately. A public reverse proxy must never expose the entire unified listener.
