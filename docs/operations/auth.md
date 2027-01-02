# Operator sign-in and access

Keep operator sign-in on the [private console origin](../../deploy/README.md). Application API keys, worker tokens and [hosted customer accounts](distribution.md) have separate purposes and permissions.

Set `AUTH_PROVIDER` consistently on every web replica. The default is `local`. The deprecated value `external` maps to `inferiaauth`.

| Mode | Identity and authorization |
| --- | --- |
| `local` | Invited accounts use passwords, an authenticator and organization roles stored in PostgreSQL. |
| `inferiaauth` | InferiaAuth supplies organization, roles and permissions in the access token. The expected audience is `APP_NAMESPACE`. |
| `oidc` | A compatible identity provider supplies an organization and groups. The gateway maps groups to catalog roles. The expected audience is `OAUTH_CLIENT_ID`. |

## Local administration

1. Follow the [Compose](containers.md) or [Kubernetes](control-plane.md) setup. A new local installation needs `SUPERADMIN_EMAIL`, an initial `SUPERADMIN_PASSWORD` and independent service and signing secrets. Keep credentials in a secret store. Changing bootstrap values does not reset an existing password or restore removed grants.
2. Open `/auth/login`, enroll an authenticator and rotate the initial password. Store recovery material separately. The dashboard prompts for enrollment. The password API can issue a session before enrollment, so verify each operator has enrolled.
3. Review **Administration → Roles** before sending invitations. The initial local `member` can create and delete deployments and issue keys. Assign a narrower role for read-only access. Public operator registration is disabled.
4. Check `GET /api/auth/me` and `GET /api/auth/permissions` using the [operator session](../../src/orchestration/API.md#open-a-session). Verify a permitted operation, a denied operation and isolation from another organization.

## Configure single sign-on

Check compatibility before switching. Both SSO modes use a public OAuth client with the authorization code flow and S256 PKCE. The implementation uses fixed paths under `EXTERNAL_AUTH_URL` and requests the scopes `openid profile email` plus `APP_NAMESPACE`. There is no discovery of alternate endpoints.

| Interface | Required behavior |
| --- | --- |
| `/oauth/authorize` | Redirect to the registered `OAUTH_REDIRECT_URI` with code and state. |
| `/oauth/token` | Exchange the code, verifier, redirect URI and client ID without a client secret. Return a signed JWT access token. |
| `/.well-known/jwks.json` | Publish Ed25519 verification keys. The [verifier](../../src/common/jwks_verifier.py) accepts EdDSA tokens with `type=access`, `exp`, `iat`, `iss`, `aud` and `sub`. |
| Identity claims | Supply a verified, unique email and an authorized `org_id` or ordered `org_ids` list. The gateway takes the first organization when `org_id` is absent. Local account lookup uses normalized email. Keep recovery addresses separate. |

Use the identity provider's exact issuer and register the full callback URL. Both SSO modes require the four settings for URL, issuer, client ID and callback. For example, an OIDC site might use this configuration in a Compose environment file.

```dotenv
AUTH_PROVIDER=oidc
EXTERNAL_AUTH_URL=https://identity.example.com
EXTERNAL_AUTH_ISSUER=https://identity.example.com
OAUTH_CLIENT_ID=inferiallm-dashboard
OAUTH_REDIRECT_URI=https://console.example.com/auth/callback
APP_NAMESPACE=inferiallm
OIDC_GROUPS_CLAIM=groups
OIDC_ROLE_MAP='{"inference-operators":"admin","inference-readers":"viewer"}'
OIDC_DEFAULT_ROLE=viewer
```

- **OIDC** uses the first matching group in token order. An empty map or no match grants `OIDC_DEFAULT_ROLE`. Restrict application access at the provider. The [catalog](../../src/api_gateway/rbac/catalog.py) grants read permissions to `viewer` and `member`. Its `admin` includes deployment deletion, key management and worker shell access. [Permission mappings](../../src/api_gateway/rbac/permissions.py) show the local checks.
- **InferiaAuth** uses `AUTH_PROVIDER=inferiaauth` and the same four connection settings. Verify the issued `permissions` and `roles`. If using startup catalog declaration, supply a short-lived `CATALOG_ADMIN_TOKEN` and optionally `EXTERNAL_SERVICE_ID`. Check the result in gateway logs. Failure does not block startup. Remove the token afterward.
- **Both modes** require HTTPS and reachable identity endpoints from the browser and gateway. For private certificates, mount the CA bundle and set `SSL_CA_BUNDLE`. Enforce multi-factor authentication and user lifecycle policy at the provider. Local user, role, password and authenticator management routes return 409 in SSO mode.

Restart the web replicas. Compose generates `/config.js` at startup. Check the browser receives the intended `AUTH_PROVIDER` and `EXTERNAL_AUTH_URL`. Remove conflicting `VITE_AUTH_PROVIDER` or `VITE_EXTERNAL_AUTH_URL` overrides. The Kubernetes example runs Uvicorn directly. For SSO, supply a matching public dashboard configuration separately and permit gateway egress to the identity service. Keep secrets out of browser configuration.

## Superadmin recovery

Before switching to SSO, test the configured local superadmin's password and authenticator. In SSO mode, use **Administrator sign in** at `/auth/login`. Direct password login is restricted to the configured superadmin email. An SSO-only installation without a local administrator needs an independently tested identity recovery procedure. The optional hosted extension requires a local superadmin for credit administration.

If sign-in fails, verify the selected database, configured email, admin membership and authenticator clock. Use the site's approved recovery procedure. Review audit records after recovery. The [bootstrap checks](../../src/api_gateway/rbac/initialization.py) deliberately preserve existing accounts and grants.

## Verify and rotate

- **Redirect fails** — check the exact callback origin and path. The dashboard starts at `/api/auth/start`. The browser returns to `/auth/callback` on the same host. Secure, HTTP-only state and verifier cookies expire after ten minutes. Keep query strings and tokens out of logs.
- **Sign-in succeeds but access fails** — inspect the expected issuer, audience, token type, organization and permissions. Check the gateway's certificate trust and key set. Verify every replica with a newly issued token.
- **Key rotation** — publish the new public key with a distinct key ID before signing with it. Allow one cache lifetime for propagation. `OAUTH_JWKS_CACHE_TTL_SECONDS` defaults to 3600. An unknown key ID can be rejected while the prior set is cached. Retain the previous key until its last valid tokens expire during planned rotation.
- **Revoke a deployment API key** — the unified process that handles revocation clears that key immediately. Requests already admitted can finish. Other replicas and separate services may retain access while their caches expire. Allow for both the gateway cache (10 seconds) and the inference cache (`CONTEXT_CACHE_TTL`, 30 seconds by default), then check that every replica rejects the key.
- **Session removal** — local logout ends the user's local sessions. The HTTP authorization cache can retain access on another replica for 30 seconds. SSO access tokens carry grants until expiry. Verify revocation and reauthentication at the provider. Dashboard sign-out attempts the InferiaAuth-specific `/api/v1/auth/sso-logout` path, so test compatibility with other providers before rollout.
