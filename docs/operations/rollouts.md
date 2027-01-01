# Replace a chat deployment without changing the customer API

Use two running deployments and one published name. Customers keep their model ID, keys and prices. You control which accounts use the new deployment. This applies to chat requests through the [hosted gateway](distribution.md). Private keys stay bound to their original deployment.

## Before you move traffic

1. Keep the existing deployment warm. Approve and launch the new one separately. Provision a distinct serving key bound to each deployment. Check that both are in the published location and have the same context limit, pricing terms, privacy controls and streaming behavior.
2. Test both keys privately. [Check for changed answers](quality.md) with the same cases on both deployments. Review long inputs, refusals and tool boundaries separately. Verify the engine bills the same token units. [Measure both recipes](tuning.md) against your traffic and latency targets. Reserve enough capacity for rollback.
3. Open **Usage → Compare deployments**. Select two deployments of the same type. Choose the same time window, then check the request count, errors, time to first token, generation speed and missed targets. Missing samples tell you nothing about quality. The report covers all traffic to those deployments, including private tests.

## Send a small group first

Suppose clients already call `support` and you have verified `support-a` and `support-b`. Generate a reviewed offer from the repository root. Supply the **names** of secret variables. Keep key values in the server secret store.

```sh
python scripts/hosted_offer.py \
  --public-id support --name "Support" \
  --deployment support-a --key-env INFERIA_SERVING_A \
  --candidate support-b --candidate-key-env INFERIA_SERVING_B \
  --candidate-channel public --candidate-percent 5 \
  --context 8192 --max-output 1024 --input-usd 0.50 --output-usd 1.50 \
  --country US --region us-east --channel both --output trial.yaml
```

Replace just this entry in your existing catalog. [Publish the file](../../plugins/hosted/README.md#publish-and-verify) to every web replica. Confirm the public catalog shows only the published name for this offer. Send a test request from each audience. Check the private deployment counters and reconcile the public charge in **Distribution**.

- `public` selects customer accounts, including invited users. Distributors stay on the original deployment in this example. To include partners explicitly, use `distributor` or `both` after checking commercial terms.
- The percentage is a share of **accounts**, not a guarantee of traffic volume. A distributor can represent many users. For a small audience, the selection may be empty or include a large buyer. Use an isolated offer for the first partner trial.
- The model name and account ID determine the group. Increasing the percentage includes the earlier group. Different replicas agree when they load the same catalog. Keep configuration changes short and drain old replicas. The gateway never retries a partially generated answer.

## Promote or roll back

Increase the share only after both deployments meet your targets under comparable load. Pause if the sample is too small or traffic differs materially. Keep distributor approval separate.

For **promotion**, keep `--public-id support`, change the main deployment and key to `support-b` and `INFERIA_SERVING_B`, and remove all four candidate flags. This moves **every published audience**, including distributors. To keep the two audiences separate, leave the public candidate at 100% instead.

For **rollback**, restore the reviewed catalog for `support-a` with no candidate. Update and verify all replicas. Drain active streams before retiring a deployment or revoking its key. Switching is operator controlled. Compare usage after the change and retain both catalog versions with the release record.

## Set a backup for chat

Use a second, healthy deployment when the first one cannot take a request. This is optional and independent of a trial. Verify the backup serves the same model version, context, location, usage units and privacy terms. Give it a different deployment name and a separate scoped key. The catalog checks for duplicates. Operators must verify the hardware, weights and access terms.

For example, add these options to the offer command above to protect distributors only.

```sh
--fallback support-spare --fallback-key-env INFERIA_SERVING_SPARE --fallback-channel distributor
```

Choose `public` for customers or `both` for both audiences. Publish the updated offer and keys together. The backup can take over from the primary or a trial deployment. Both paths use the same published price, one credit reservation and one request ID.

| What happens | Result |
| --- | --- |
| No healthy worker, open circuit, full deployment queue or failure to connect to the engine | The gateway tries the approved backup once. If neither can accept the request, it releases the hold. |
| Global capacity limit, authentication, quota or policy rejection | The request stops. The backup cannot bypass these limits. |
| The engine returned an error, the connection failed after dispatch or the stream was interrupted | No replay. Review any pending hold by request ID before resubmitting. |

Check the connection and queue timeouts against the customer's deadline. In staging, make the first deployment unreachable while leaving its registration intact. Verify the response, one charge and one increase in `inferia_hosted_chat_failovers_total` on the private metrics endpoint. Test an ineligible account and interrupt a stream. Restore the primary and confirm new requests return to it after recovery. To disable the backup, remove all three flags and republish the catalog.
