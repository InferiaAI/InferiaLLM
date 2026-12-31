# Access and administration

The [web process](../unified_web/app.py) mounts this API at `/api`. Clients send model requests to [the inference gateway](../inference/README.md) under `/inf`. Keep the management and internal routes private.

| Responsibility | Start here |
| --- | --- |
| Sign-in, organization membership and permissions | [Identity middleware](rbac/middleware.py) · [Permission catalog](rbac/catalog_declare.py) · [Authentication modes](../../docs/operations/auth.md) |
| Key issuance, access checks and daily quotas | [Key management](management/api_keys.py) · [Policy engine](policy/engine.py) |
| Organization settings, deployments and usage | [Management routes](management/router.py) · [Reports](management/insights.py) |
| Internal identity and deployment lookup | [Internal middleware](gateway/internal_middleware.py) · [Context resolution](gateway/router.py) |
| Operator activity | [Audit service](audit/service.py) · [Security controls](../../docs/operations/security.md) |

## Verify a change

Run `uv run --locked --extra dev pytest src/tests/api_gateway` against a disposable test database prepared with the [contributor instructions](../../CONTRIBUTING.md). Include denied requests, revoked keys and isolation between organizations. Use the [serving lab](../../docs/operations/simulation.md) to compare response totals with the reports.

For customer access, expose only the [documented public methods and paths](../../docs/operations/distribution.md#prepare-the-service) on a separate origin. Keep credit grants, organization administration and internal service keys off that origin.
