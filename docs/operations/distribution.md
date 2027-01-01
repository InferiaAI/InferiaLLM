# Offering hosted inference

Install the optional [hosted extension](../../plugins/hosted/) for a customer portal, separate distributor credentials and prepaid text chat. A private installation can leave it disabled. Operators issue credit manually. Payment processing, email verification, password recovery and automated partner invoicing require separate systems.

## Where to find it

Sign in as the local superadmin and open **Workspace → Distribution**. The operator console stays private. Customers only need the separate portal at `/api/hosted/`. The [interactive preview](simulation.md#interactive-preview) uses a disposable public-signup example.

| Tab | Use it for |
| --- | --- |
| Access | Open the portal, set registration, invite employees, find an account and record a credit or suspend access |
| Distributors | Review partner endpoints, issue an independent key, rotate it, manage credit and download a monthly statement |
| Traffic & charges | Compare reserved, released and settled activity and token counts by channel over the selected UTC calendar days |

## Prepare the service

1. Create a dedicated serving organization. Deploy each approved model and verify that the engine enforces the configured context and output limits and reports final token counts for both ordinary and streamed requests.
2. With `api_key:create`, call `POST /api/management/api-keys` with `name` and `deployment_id` for each serving deployment. Inject each returned `secret_key` through a server-side secret manager into the variable named by `service_key_env`. Restrict these keys to serving traffic. Check every existing unbound key before upgrade, since older deployment deletions could leave keys with organization-wide access. Rotate or revoke ambiguous keys. Verify denials across replicas after authorization caches expire.
3. In the same environment as InferiaLLM, run `pip install ./plugins/hosted`. Copy [models.example.yaml](../../plugins/hosted/models.example.yaml) to a private configuration file. Replace the example model ID with its deployment name and set both `public` and `distributor` explicitly per offer. Check the region, costs and supported features. The example expects `INFERIA_SERVING_LAB_KEY`.
4. For both migration and runtime, set `INFERIA_HOSTED_ENABLED=true` and point `INFERIA_HOSTED_MODELS_FILE` at the absolute catalog path. Set `INFERIA_EXTENSIONS=hosted` or include `hosted` in an existing comma-separated list of required extensions. Explicit selection makes a missing plugin or failed migration stop startup. Set `INFERIA_HOSTED_PUBLIC_ORIGIN` to an HTTPS origin without a path, such as `https://inference.example.com`. This is used to build links for the operator. It does not configure DNS, TLS or ingress. Run `inferiallm migrate` and restart the unified server. Its gateway connects to the inference service over loopback on `APP_PORT`. Check `GET /api/hosted/catalog` and verify that anonymous access to `/api/hosted/v1/models` returns 401. Roll out the same catalog to every replica.

For Compose, include `hosted` in `INFERIA_BUILD_PLUGINS` and rebuild. Put the deployment catalog in a locally managed file under the mounted `deploy/recipes` directory and set `INFERIA_HOSTED_MODELS_FILE=/etc/inferia/recipes/hosted.yaml`. Keep the serving keys in runtime secrets. Never put secrets in the catalog. The first reporting migration reads previous reservations and blocks new writes while building totals. Drain traffic, back up the ledger and time the upgrade on a restore before scheduling production.

Use a dedicated HTTPS origin. Allow only the methods and paths listed below on the public ingress, relative to `/api/hosted`. Keep the dashboard, `/inf`, worker routes, management API and all `/admin` paths private. Disable response caching and stream buffering. Strip untrusted forwarding headers and set shared IP, account and concurrency limits at the edge. The signup and login limits are per process. Redact credentials and submitted content from logs.

| Method | Paths | Credential |
| --- | --- | --- |
| GET | `/`, `/app.js`, `/style.css`, `/logo.svg`, `/catalog` | Public |
| POST | `/signup`, `/login` | JSON email and password. Invited signups also send `invitation_token`. |
| GET | `/account` | Customer session bearer |
| POST | `/keys/rotate`, `/logout` | Customer session bearer |
| GET | `/v1/models` | Hosted API key bearer |
| POST | `/v1/chat/completions` | Hosted API key bearer |

## Customer access

Each new installation starts with registration **closed** unless the initial migration explicitly sets `INFERIA_HOSTED_SIGNUP_MODE`. Later migrations preserve the operator’s choice. In **Distribution → Access**, choose who can sign up.

- **Closed** pauses new registrations and invitation redemption. Use this while preparing a launch.
- **Invitation only** restricts new accounts to approved email addresses with a matching single-use code. Choose **Save access**. Under **Invite customers**, paste addresses or import a single-column CSV or text file with up to 250 addresses. Select **Generate codes** and deliver each code privately to the intended mailbox using your own verified channel. Codes expire in seven days. Reissuing replaces the previous code. Only digests are stored. InferiaLLM sends no email.
- **Anyone** allows public self-registration, invalidating pending invitations. A publicly registered email address is self-declared. Do not use it as evidence of employment.

Changing registration leaves existing accounts active. Before switching a public portal to employees only, review the customer list, suspend unauthorized accounts and verify denials. Suspension is one-way through this interface. Use a separate installation when isolation from previous customers is required.

Open `/api/hosted/` and register with an email and a password of 12–72 UTF-8 bytes. Save the returned key in a secret manager. Customers start at zero credit. Signup creates no management user. A new login replaces the previous 12-hour session. The portal shows spendable credit, outstanding holds and the last ten requests. Rotation replaces the single active API key. Signing out ends the session and leaves the API key active.

Set the OpenAI client base URL to `https://<public-host>/api/hosted/v1`. Use the hosted key, a published model ID and text messages. Include a distinct `Idempotency-Key` header for each logical request. Reusing an admitted key on the same account returns 409, even after a refund. Check the account before retrying an interrupted request.

## Operator grants and distributors

On the private origin, sign in as the configured **local superadmin** at `POST /api/auth/login` with JSON fields `username` (the superadmin email), `password` and `totp_code` if enabled. Send the returned `access_token` as a bearer token. Customer, distributor and external SSO sessions cannot grant credit. The following paths are relative to `/api/hosted/admin`.

| Operation | Method and path | Input or effect |
| --- | --- | --- |
| Issue a distributor key | `POST /distributors` | JSON `{"email":"partner@example.com"}`. Store the returned account ID and deliver the one-time key securely. |
| Rotate a distributor key | `POST /distributors/{account_id}/keys/rotate` | Immediately replaces the old key for new requests. |
| Inspect an account | `GET /accounts/{account_id}` | Check the ID, account type, status and balance before applying a grant. |
| Credit either account type | `POST /credits` | JSON `{"account_id":"<uuid>","amount_micros":25000000,"reference":"order-372"}` grants $25. Reuse the same unique reference on retry. An exact replay returns `credited: false`. Conflicting terms return 409. |
| Stop access | `POST /accounts/{account_id}/suspend` | Disables new authentication and reservations. In-flight work may still settle. No reactivation endpoint is provided. |

The distributor key sees only offers marked `distributor: true` and uses the same prepaid enforcement. Test the partner feed, ordinary chat and streaming with a separate budget. Selling to OpenRouter requires a [provider application](https://openrouter.ai/providers/apply) and validation against its [integration contract](https://openrouter.ai/docs/guides/providers/integration). Check per-token USD costs, context limits, supported modalities, final usage, data-center location, privacy policy and settlement terms with the partner. The outbound OpenRouter adapter sends traffic to OpenRouter. It does not publish this service.

### OpenRouter handoff

1. Select a funded distributor account. Check its allowed model IDs in the versioned site catalog. All distributors share the distributor offers. Use separate installations for partners with incompatible catalogs.
2. Confirm that the public gateway permits only the required routes. Using that account’s key, test `GET /api/hosted/v1/models` and both modes of `POST /api/hosted/v1/chat/completions`. Verify pricing per token, regions, supported parameters and final usage. Submit the feed to the [provider schema validator](https://openrouter.ai/docs/guides/providers/integration).
3. Apply through the [provider program](https://openrouter.ai/providers/apply), arrange monthly invoicing, agree on region and privacy terms, and complete joint testing. Share the dedicated key securely only after agreeing on scope. The platform does not submit an application, send invoices or collect payment.
4. Download the UTC statement and reconcile each model against the partner’s records. Check pending requests, discounts and rounding before invoicing. The prepaid balance is the internal spending limit for the key. A manual grant increases that limit. It is neither a payment nor revenue.

Statements group requests by admission month in UTC. A late settlement updates that month. Pending work has no reported charge. Released rows had no charge and zero recorded usage. Charged amounts are integer millionths of a dollar. They exclude refunds outside this ledger, payment fees and hardware costs. Reports exclude rejected requests that never reserved funds. Use independent gateway monitoring for attempted traffic.

## Metering and recovery

Rates are integer millionths of a US dollar per million tokens. The gateway reserves the full configured input ceiling plus the requested output limit. It rounds the combined charge up once to a whole microdollar. At $0.50 input and $1.50 output per million, a 4,096 input ceiling and 128 output limit hold 2,240 microdollars. Actual usage of 1,200 input and 100 output costs 750 and releases 1,490.

- PostgreSQL serializes concurrent spending. Insufficient available credit returns 402 before dispatch. A connection failure or upstream 4xx releases the hold.
- Inspect `GET /admin/pending` under the hosted prefix. This list includes active work. Investigate aged holds against the inference request ID before intervening. Interrupted streams, missing or invalid usage and ambiguous upstream failures can leave funds held.
- Preserve dated catalog versions alongside deployment logs. For a confirmed completed operation, calculate the charge from the original rates and authoritative usage. Send `POST /admin/settle` with `{"request_id":"<uuid>","charge_micros":750,"input_tokens":1200,"output_tokens":100,"reason":"Recovered final engine usage"}`. To release a confirmed failed request, use zero charge and zero counts with an audit reason. The ledger records the operator and rejects conflicting settlements or charges above the hold.

Before handling money, establish proof of account ownership, a recovery process and a reconciliation schedule. For automated top-ups, create server-owned orders and verify signed payment notifications, final status, currency, account and amount. Use the payment ID as the stable grant reference. Account for refunds and disputes in a separate audited workflow. A browser redirect cannot establish payment. See [Stripe fulfillment](https://docs.stripe.com/checkout/fulfillment) and [webhook signatures](https://docs.stripe.com/webhooks/signature) for one implementation option.
