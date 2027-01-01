# Offering hosted inference

Install the optional [hosted extension](../../plugins/hosted/) for a customer portal, separate distributor credentials and prepaid inference. A private installation can leave it disabled. Operators issue credit manually. Payment processing, email verification, password recovery and automated partner invoicing require separate systems.

## Where to find it

Sign in as the local superadmin and open **Workspace → Distribution**. The operator console stays private. Customers only need the separate portal at `/api/hosted/`. The [interactive preview](simulation.md#interactive-preview) uses a disposable public-signup example.

| Tab | Use it for |
| --- | --- |
| Access | Open the portal, set registration, invite employees, find an account and record a credit or suspend access |
| Distributors | Review partner endpoints, issue an independent key, rotate it, manage credit and download a monthly statement |
| Traffic & charges | Compare reserved, released and settled activity and token counts by channel over the selected UTC calendar days |

## Prepare the service

1. Create a dedicated serving organization. Verify each [model and output format](model-support.md) privately. For chat, confirm the engine enforces context and output limits and reports final token counts for both ordinary and streamed requests.
2. With `api_key:create`, call `POST /api/management/api-keys` with `name` and `deployment_id` for each serving deployment. Inject each returned `secret_key` through a server-side secret manager into the variable named by `service_key_env`. Restrict these keys to serving traffic. Check every existing unbound key before upgrade, since older deployment deletions could leave keys with organization-wide access. Rotate or revoke ambiguous keys. Verify denials across replicas after authorization caches expire.
3. In the same environment as InferiaLLM, run `pip install ./plugins/hosted`. [Generate a catalog](../../plugins/hosted/README.md) with the deployment name, region, prices and audience. Chat offers use a shared prompt and reply limit. For an engine with separate limits, see [models.example.yaml](../../plugins/hosted/models.example.yaml). Set `INFERIA_HOSTED_SUPPORT_EMAIL` to a public billing mailbox so customers can request credit.
4. For both migration and runtime, set `INFERIA_HOSTED_ENABLED=true` and point `INFERIA_HOSTED_MODELS_FILE` at the absolute catalog path. Set `INFERIA_EXTENSIONS=hosted` or include `hosted` in an existing comma-separated list of required extensions. Explicit selection makes a missing plugin or failed migration stop startup. Set `INFERIA_HOSTED_PUBLIC_ORIGIN` to an HTTPS origin without a path, such as `https://inference.example.com`. This is used to build links for the operator. It does not configure DNS, TLS or ingress. Run `inferiallm migrate` and restart the unified server. Its gateway connects to the inference service over loopback on `APP_PORT`. Check `GET /api/hosted/catalog` and verify that anonymous access to `/api/hosted/v1/models` returns 401. Roll out the same catalog to every replica.

For Compose, include `hosted` in `INFERIA_BUILD_PLUGINS` and rebuild. [Install the catalog for the container user](../../plugins/hosted/README.md#publish-and-verify) and set `INFERIA_HOSTED_MODELS_FILE=/etc/inferia/recipes/hosted.yaml`. Keep serving keys in runtime secrets. The first reporting migration reads previous reservations and blocks new writes while building totals. Drain traffic, back up the ledger and time the upgrade on a restore before scheduling production.

Use a dedicated HTTPS origin. Allow only the methods and paths listed below on the public ingress, relative to `/api/hosted`. Keep the dashboard, `/inf`, worker routes, management API and all `/admin` paths private. Disable response caching and stream buffering. Redact credentials and submitted content from logs.

Replace incoming forwarding headers at the edge. Set `FORWARDED_ALLOW_IPS` to the trusted proxy addresses as seen by the application. Avoid `*`. Verify two client addresses get separate login limits. Signup and login share a per-process limit of ten attempts per minute per address and per email. Apply shared limits across replicas at the edge.

| Method | Paths | Credential |
| --- | --- | --- |
| GET | `/`, `/app.js`, `/style.css`, `/logo.svg`, `/catalog` | Public |
| POST | `/signup`, `/login` | JSON email and password. Invited signups also send `invitation_token`. |
| GET | `/account` | Customer session bearer |
| POST | `/keys/rotate`, `/logout` | Customer session bearer |
| GET | `/v1/models`, `/v1/services` | Hosted API key bearer |
| POST | `/v1/chat/completions` | Hosted API key bearer |
| POST | `/v1/ocr`, `/v1/rerank`, `/v1/embeddings`, `/v1/audio/speech`, `/v1/audio/transcriptions`, `/v1/images/generations`, `/v1/videos/generations` | Hosted API key bearer. Allow only the services you publish. |
| GET, POST | `/v1/videos/jobs` | Hosted API key bearer for [resumable videos](video-jobs.md). Allow only when enabled. |

## Customer access

Each new installation starts with registration **closed** unless the initial migration explicitly sets `INFERIA_HOSTED_SIGNUP_MODE`. Later migrations preserve the operator’s choice. In **Distribution → Access**, choose who can sign up.

- **Closed** pauses new registrations and invitation redemption. Use this while preparing a launch.
- **Invitation only** restricts new accounts to approved email addresses with a matching single-use code. Choose **Save access**. Under **Invite customers**, paste addresses or import a single-column CSV or text file with up to 250 addresses. Select **Generate codes** and deliver each code privately to the intended mailbox using your own verified channel. Codes expire in seven days. Reissuing replaces the previous code. Only digests are stored. InferiaLLM sends no email.
- **Anyone** allows public self-registration, invalidating pending invitations. A publicly registered email address is self-declared. Do not use it as evidence of employment.

Changing registration leaves existing accounts active. Before switching a public portal to employees only, review the customer list, suspend unauthorized accounts and verify denials. Suspension is one-way through this interface. Use a separate installation when isolation from previous customers is required.

### Verify the first customer charge

1. Register at `https://<public-host>/api/hosted/`. Use a password of at least 12 characters and at most 72 UTF-8 bytes. Save the one-time API key in a secret manager. The customer starts with $0 and has no management access.
2. Choose **Add credit**. Send the provider the account ID and amount. After confirming payment separately, the operator records the credit in **Distribution → Access** using a unique order reference. Refresh the portal and match the credit to the amount received.
3. For a fixed price, use **Use a service** and match the returned charge against the listing. For chat, select a model under **Estimate a request**. Compare its estimated cost with the temporary hold. Choose **Test a request**, enter the key and confirm the call. Check the token counts, charge and request ID in the activity table. Verify the remaining balance and release of unused credit. Repeat with streaming through the API before inviting a wider audience.

A new login replaces the previous 12-hour session. Replacing the key invalidates the old key for new calls. Signing out ends the session and leaves the key active.

For chat, set the OpenAI client base URL to `https://<public-host>/api/hosted/v1`. Use the hosted key, a published model ID and text messages. The JSON body limit is 256 KiB. Include a distinct `Idempotency-Key` header for each logical request. Reusing an admitted key on the same account returns 409, even after a refund. Disable automatic retries and check activity after an interrupted request. Match `X-Hosted-Request-ID` to the ledger. Successful non-streamed replies also include `X-Hosted-Charge-Micros` in millionths of a US dollar.

### Check a fixed price

Use the customer or partner key with `GET /api/hosted/v1/services`. The response lists the allowed tasks, price in millionths of a dollar, limits and paths relative to `/api/hosted`. The separate OpenRouter feed at `/v1/models` lists chat only. Verify each partner can use the service contract before enabling it.

[Configure a fixed price](../../plugins/hosted/README.md#price-one-result) and test one successful request, one rejected input and one duplicate. The full price is reserved once. The gateway charges when it prepares a result in the expected format. A timeout or unusable upstream response releases the reservation. A client disconnect after generation can still incur a charge. Check account activity before retrying. A crash during settlement requires ledger reconciliation.

Direct requests allow 30 seconds for upload and 120 seconds for generation, including video polling. For longer videos, enable [resumable jobs](video-jobs.md). The customer can reconnect and retrieve the file within one hour of submission. Verify that a repeated download settles the price only once.

Set edge timeouts accordingly. Each web process admits eight active service calls by default. Set `INFERIA_HOSTED_SERVICE_CONCURRENCY` from 1 to 64 based on measured memory and upstream capacity. At the limit a new request receives 429 before billing.

### Set access and limits

In **Distribution → Distributors**, enter a partner email and select the models in the contract. **All distributor models** includes future listings. Use **Manage → Edit access** to change a key's selection. Rotation keeps the same selection. Removing access blocks new calls and video retrieval. Finish pending jobs first if delivery is required. Never reuse a published ID for a different product.

For a customer or distributor, open **Manage → Open request limit**. Choose a limit based on a [load test](load-testing.md) and the share of capacity you can spare. It applies across all gateways using the same database. A limit of 8 allows eight outstanding requests across all models. The ninth gets HTTP 429 and a retry delay without a charge. Reducing a limit lets existing work finish.

Free calls, unfinished videos and unresolved charges count until settlement or release. Investigate [pending charges](#metering-and-recovery) if slots stay occupied. Keep separate edge limits on requests per minute, upload size and sign-in attempts.

**Upgrade.** Drain traffic, back up the database and run `inferiallm migrate` with the hosted plugin enabled. The new pending-request index scans the request history. Time the migration on a restored copy first. Replace every serving replica before relying on these controls. Older versions ignore them. Existing accounts start without a limit and existing distributors retain all distributor listings. Review both before reopening traffic.

## Operator grants and distributors

On the private origin, sign in as the configured **local superadmin** at `POST /api/auth/login` with JSON fields `username` (the superadmin email), `password` and `totp_code` if enabled. Send the returned `access_token` as a bearer token. Customer, distributor and external SSO sessions cannot grant credit. The following paths are relative to `/api/hosted/admin`.

| Operation | Method and path | Input or effect |
| --- | --- | --- |
| Issue a distributor key | `POST /distributors` | `{"email":"partner@example.com","model_ids":["support"]}`. Omit `model_ids` for all current and future distributor offers. Store the returned account ID and deliver the one-time key securely. |
| Change partner access | `PUT /distributors/{account_id}/models` | `{"model_ids":["support","search"]}`. Choose 1–256 distinct published distributor IDs. Send `{"model_ids":null}` for all. Suspend the account to stop access. |
| Limit simultaneous work | `PUT /accounts/{account_id}/limit` | `{"pending_limit":8}`. Use 1–100,000 or `null` to remove the limit. |
| Rotate a distributor key | `POST /distributors/{account_id}/keys/rotate` | Immediately replaces the old key for new requests. |
| Inspect an account | `GET /accounts/{account_id}` | Check the ID, account type, status and balance before applying a grant. |
| Credit either account type | `POST /credits` | JSON `{"account_id":"<uuid>","amount_micros":25000000,"reference":"order-372"}` grants $25. Reuse the same unique reference on retry. An exact replay returns `credited: false`. Conflicting terms return 409. |
| Stop access | `POST /accounts/{account_id}/suspend` | Disables new authentication and reservations. In-flight work may still settle. No reactivation endpoint is provided. |

The distributor key sees only offers marked `distributor: true` and uses the same prepaid enforcement. Test the partner feed, ordinary chat and streaming with a separate budget. Selling to OpenRouter requires a [provider application](https://openrouter.ai/providers/apply) and validation against its [integration contract](https://openrouter.ai/docs/guides/providers/integration). Check per-token USD costs, context limits, supported modalities, final usage, data-center location, privacy policy and settlement terms with the partner. The outbound OpenRouter adapter sends traffic to OpenRouter. It does not publish this service.

### OpenRouter handoff

1. Select a funded distributor account. Match the approved model IDs and request limit to its contract. Check that a model outside its selection is absent from discovery and returns 404 without a charge. Prices and regions belong to each listing. Use distinct listings when the terms differ.
2. Confirm that the public gateway permits only the required routes. Using that account’s key, test `GET /api/hosted/v1/models` and both modes of `POST /api/hosted/v1/chat/completions`. Verify pricing per token, regions, supported parameters and final usage. Submit the feed to the [provider schema validator](https://openrouter.ai/docs/guides/providers/integration).
3. Apply through the [provider program](https://openrouter.ai/providers/apply), arrange monthly invoicing, agree on region and privacy terms, and complete joint testing. Share the dedicated key securely only after agreeing on scope. The platform does not submit an application, send invoices or collect payment.
4. Download the UTC statement and reconcile each model against the partner’s records. Check pending requests, discounts and rounding before invoicing. The prepaid balance is the internal spending limit for the key. A manual grant increases that limit. It is neither a payment nor revenue.

Statements group requests by admission month in UTC. A late settlement updates that month. Pending work has no reported charge. Released rows had no charge and zero recorded usage. Charged amounts are integer millionths of a dollar. They exclude refunds outside this ledger, payment fees and hardware costs. Reports exclude rejected requests that never reserved funds. Use independent gateway monitoring for attempted traffic.

## Metering and recovery

For token billing, test the engine with a prompt just beyond its limit, including formatting. It must reject excess input before generation. With `shared_context: true`, the prompt and reply together must fit `max_input_tokens`. Otherwise the prompt alone must stay within that ceiling even for a one-token reply. In both modes the reply must respect the requested limit.

Rates are integer millionths of a US dollar per million tokens. The gateway reserves the full configured input ceiling plus the requested output limit. It rounds the combined charge up once to a whole microdollar. At $0.50 input and $1.50 output per million, a 4,096 input ceiling and 128 output limit hold 2,240 microdollars. Actual usage of 1,200 input and 100 output costs 750 and releases 1,490.

- PostgreSQL serializes concurrent spending. Insufficient available credit returns 402 before dispatch. A connection failure or upstream 4xx releases the hold.
- Inspect `GET /admin/pending` under the hosted prefix. This list includes active work. Investigate aged holds against the inference request ID before intervening. Interrupted streams, missing or invalid usage and ambiguous upstream failures can leave funds held.
- Preserve dated catalog versions alongside deployment logs. For a confirmed completed operation, calculate the charge from the original rates and authoritative usage. Send `POST /admin/settle` with `{"request_id":"<uuid>","charge_micros":750,"input_tokens":1200,"output_tokens":100,"reason":"Recovered final engine usage"}`. To release a confirmed failed request, use zero charge and zero counts with an audit reason. The ledger records the operator and rejects conflicting settlements or charges above the hold.

Before handling money, establish proof of account ownership, a recovery process and a reconciliation schedule. For automated top-ups, create server-owned orders and verify signed payment notifications, final status, currency, account and amount. Use the payment ID as the stable grant reference. Account for refunds and disputes in a separate audited workflow. A browser redirect cannot establish payment. See [Stripe fulfillment](https://docs.stripe.com/checkout/fulfillment) and [webhook signatures](https://docs.stripe.com/webhooks/signature) for one implementation option.
