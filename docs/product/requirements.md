# InferiaLLM product requirements

## The customer

A GPU cloud or data center has capacity, a team that runs it and customers who want to buy inference. The platform should let that team turn capacity into a measurable service. The operator retains control over model licenses, infrastructure, price, data retention and who can buy each model.

For chat, measure **cost per million output tokens delivered within the promised latency**. For media, measure cost per completed image, clip or minute of audio at the advertised quality. Track idle capacity, failed requests and the cost of loading a model. A faster benchmark has little value if it raises customer wait times or leaves invoices unverifiable.

## Roles and access

These are responsibilities. A deployment may map several of them to one person. Use the permissions available in [the identity service](../../src/api_gateway/rbac) to grant the minimum access required.

| Role | May do | Boundary |
| --- | --- | --- |
| Installation administrator | Install packages, configure providers, publish [approved recipes](../operations/recipes.md), manage secrets and set resource limits | The operator controls files, network policy and cluster permissions outside the dashboard |
| Organization administrator | Invite members, grant roles, configure pools and issue scoped keys | Organization ownership is checked server-side |
| Model operator or data scientist | Review an approved pool recipe, name the deployment, test it and retire it | Requires deployment permissions. The controller resolves model and runtime settings from the reviewed recipe |
| Reliability operator | Inspect queue length, failed requests, accelerator availability and latency | Scrape private metrics and use scoped log access. Prompt capture needs a retention policy |
| Private application | Invoke a deployment with its API key | A deployment key loses access when its deployment is removed, subject to cached authorization |
| Customer | Register, rotate a personal key, view balance and use approved public models | No management session or infrastructure rights |
| Distributor | Retrieve approved models and serve requests using a separately funded key | No public signup for distributor status. The provider agreement is managed externally |
| Billing operator | Record a verified top-up and resolve an interrupted request | Currently restricted to the local superadmin. A finance-only role is a future control |

## Deployment choices

- **Deploy a recipe** ties a launch to a specific pool, recipe ID and reviewed digest. The starting catalog is empty. The infrastructure administrator owns approval and the model operator chooses among compatible entries. A changed recipe must be reviewed again.
- **Connect endpoint** registers an existing [chat, image, video, embedding or audio service](../operations/model-support.md) independently of pool recipes. The service owner supplies the upstream model ID and verifies compatibility. The infrastructure administrator limits network access.
- **Model cache** lets a superadmin inspect or delete shared local copies. A cached artifact alone cannot authorize a deployment. Downloads and imports remain available through the permission-checked API.

## Release acceptance

| User story | Passing evidence | Current boundary |
| --- | --- | --- |
| A site connects a new fleet | Only enabled sites appear, registration is authenticated, capacity is correct and a broken worker disconnects | Registration and readiness tests run locally. Validate networking and device visibility on site |
| An operator launches a model | The reviewed recipe matches the stored settings, an outdated digest is refused, placement respects capacity and a ready replica answers a real prompt | The simulator exercises an existing endpoint. Validate actual GPU memory, model quality, licensing and failure cleanup on site |
| An operator [combines running deployments](../operations/multi-model.md) | Compare two chat responses, review a draft or validate a voice recording through transcription, chat and speech synthesis | Verify each model, authorization, timeout behavior and data handling separately. The text echo lab cannot evaluate speech or reasoning |
| An application requests a file or a vector | A valid result matches its published format and charge. A duplicate cannot generate another bill. | The lab uses fixed outputs. Decode real samples on the target hardware and confirm their quality. |
| Traffic grows | Queue limits hold, healthy replicas receive traffic and the service recovers after the burst | [Measurements](../operations/simulation.md) cover one host. Check replica loss, model reload and scale-in on a cluster |
| A customer buys usage | An empty balance blocks dispatch, duplicate funding stays single, valid engine counts settle exactly once and unresolved holds remain inspectable | Manual credit grants. Payment collection, taxes, refunds, ownership verification and account recovery require operational integration |
| A partner routes traffic | Partner sees only permitted models, ordinary and streamed responses settle and key rotation works | Local partner account tested. An external partner must accept the feed and terms |

## Commercial options

Keep authorization checks and tenant isolation active on every installation. The smallest private edition has local users, roles, deployment keys and enforcement. A hosted sales package can be distributed independently. Enterprises could later purchase account synchronization, custom approval workflows, advanced reports or partner connectors.

Today, an operator can omit a package, select allowed extensions and disable hosted routes. Anyone controlling the host can change these settings. **There is no commercial license enforcement in this release.**

For a future paid edition, distribute the paid package through a private registry after customer approval. Issue an offline-verifiable entitlement scoped to the customer, installation, features and expiry. Verify it with an established signing library and a pinned issuer key. Check it on the server before enabling paid operations and record decisions. Keep renewal and verification off the inference request path. Test missing, expired, wrong-installation and revoked grants. Publish grace and offline renewal terms before activation.

On expiry, stop new paid provisioning and admissions according to the agreed policy. Let existing streams settle, preserve balances and permit data export, incident response and safe shutdown. Never disable basic permission checks or require a remote licensing call to serve private traffic.
