# Security controls and evidence

An installation spans the control plane, gateway, worker hosts, model registry, serving network, identity provider, secrets, logs, backups and any commercial processor. Record which company operates each part, which customers share it and which data crosses that boundary. The following is an operating checklist for a future SOC 2 examination. It does not establish compliance or provide an auditor's opinion.

## Minimum release checks

| Control | Action | Evidence to retain privately |
| --- | --- | --- |
| Access | Require MFA for operators. Give only the necessary organization permissions. Separate platform, finance and customer credentials. Test revocation on every gateway after cache expiry. Review accounts quarterly and on a role change. | Role export, sign-in and offboarding samples, denied cross-organization tests, approval record |
| Network | Start with [private listeners](containers.md#publish-only-the-ports-you-need). Terminate TLS, allow only trusted forwarding addresses and restrict egress to approved upstreams. Keep PostgreSQL, Redis, orchestration, workers, shell access and metrics private. | Ingress rules, permitted origins, namespace policies, evidence of rejected management requests from a customer network |
| Secrets | Use a secret manager. Generate independent user, worker, internal, database and log keys. Never expose the Docker socket to tenants. Limit credentials to each process. Back up encryption material separately. | Secret identifiers and owners, rotation dates and restore results. Never store the values in the evidence file |
| Supply chain | Follow [the release policy](../../SECURITY.md). Require peer review, protected branches and tags, isolated build credentials and approved artifact digests. Inventory driver, model and serving images separately. | Review links, check outputs, package inventory, container reports, deployed digest and release approval |
| Privacy | Decide whether prompts, completions or client IPs may be retained. Disable unnecessary capture. Verify redaction and test deletion for backups and logs too. | Data inventory, retention schedule, redacted examples, customer authorization and deletion test |
| Availability | Exercise overload, recovery and replica loss at the agreed request mix. Monitor queue depth, admission errors, time to first text, database saturation, cache health, storage and unsettled charges. | Service definitions, alert tests, measured limits, incidents and corrective actions |
| Billing | Verify the served model, price and source of usage before enabling sales. Require independent confirmation for manual credits. Reconcile reserved and settled usage daily. | Payment reference, approver, unique grant ID and daily reconciliation. Do not retain payment card data |
| Recovery | Encrypt backups and rehearse restores in isolation. Agree on maximum downtime and data loss. Stop new writes during recovery, then reconcile ledger changes and outstanding holds. | Measured restore time and data loss, schema revision, latest reconciled request and recovery sign-off |

Run these controls throughout the review period. Export security and financial events to access-restricted, tamper-resistant storage outside the application database. Database owners can change local records. GitHub workflow retention is short and is unsuitable as the only evidence store.

## Inference privacy

Leave `INFERIA_LOG_CLIENT_IPS=false` on the gateway and inference processes. The default suppresses client addresses before inference logging, omits stored addresses on reads and disables IP reports, filters and exports. Existing records are preserved. New organizations start with prompt capture off. Check **Organization** after upgrades because earlier choices are preserved. Settings changes do not remove backups, archived exports or existing rows.

Only set `INFERIA_LOG_CLIENT_IPS=true` when the site has documented its purpose, access, retention and deletion procedure. Use exactly lowercase `true` and restart every replica together. Confirm the proxy overwrites forwarded addresses and that only its trusted addresses appear in `FORWARDED_ALLOW_IPS`. With reporting on, Usage can display historical addresses again. Treat saved reports as sensitive.

The packaged web servers disable routine access logs. The private nginx example records timing, method, status and size. Addresses may still appear in error logs, authentication and audit events, traces, temporary rate-limit state, load balancers and upstream services. Set each retention policy separately. Keep abuse prevention enabled. Review [OWASP logging guidance](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html) and the site's legal obligations before collecting identifiers.

After a rollout, issue test requests and inspect the new rows in a restricted session. Record counts only. The [disposable test](simulation.md#interactive-preview) also checks the database and the dashboard filter response.

```sql
SELECT count(*) AS requests, count(ip_address) AS addresses,
       count(*) FILTER (WHERE coalesce(request_payload::text, 'null') != 'null') AS bodies
FROM inference_logs
WHERE created_at >= (now() AT TIME ZONE 'UTC') - interval '5 minutes';
```

## Worker enrollment and retirement

Fresh setup creates an independent `INFERIA_WORKER_JWT_SECRET`. On an older deployment, preserve the existing signing value for enrolled workers when separating it from user sessions. Regenerating the setup file with `--force` rotates the user signing key. Review the proposed file before rollout because it also regenerates other configuration. Re-enroll workers in a maintenance window to rotate their signing key. Revoking one host should close its channel immediately and prevent a later reconnect.

Treat the worker daemon as privileged. It can create containers and inspect devices. Use dedicated hosts, a patched runtime, trusted engine images and private networking. Before removing an operator-managed pool, stop deployments, verify that engine containers have exited, revoke each worker and remove its local credentials. The dashboard deletion endpoint rejects attached machines. Verify the underlying cloud inventory separately.

## When a check fails

1. Assign an incident owner. Record the first observation, affected releases, organizations, entitlement scope and potential impact. Preserve access-controlled evidence without collecting additional customer content.
2. Contain the incident. Withdraw the affected route, isolate a host, revoke a compromised key or suspend new paid calls as appropriate. Preserve active balances and identifiers for settlement.
3. Review upstream advisories and supported fixes. Rebuild from a reviewed lock, retest affected controls and verify the digest actually deployed. If no fix is available, remove the affected component or require a documented, time-limited risk decision.
4. Restore in stages, observe error rates and reconcile usage. Record who approved recovery. Follow customer agreements and consult the responsible legal and privacy teams for notification decisions.
5. Document what failed, the time to detect and recover, and follow-up work with owners. Verify the corrective action in the next exercise.

Use the [AICPA SOC resources](https://www.aicpa-cima.com/resources/landing/system-and-organization-controls-soc-suite-of-services) to agree scope with your auditor. [NIST's Secure Software Development Framework](https://csrc.nist.gov/pubs/sp/800/218/final) and [GitHub's Actions security guidance](https://docs.github.com/en/actions/reference/security/secure-use) provide additional guidance for code review and release controls.
