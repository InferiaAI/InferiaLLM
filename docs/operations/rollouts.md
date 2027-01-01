# Replace a chat deployment without changing the customer API

Use two running deployments and one published name. Customers keep their model ID, keys and prices. You control which accounts use the new deployment. This applies to chat requests through the [hosted gateway](distribution.md). Private keys stay bound to their original deployment.

## Before you move traffic

1. Keep the existing deployment warm. Approve and launch the new one separately. Provision a distinct serving key bound to each deployment. Check that both are in the published location and have the same context limit, pricing terms, privacy controls and streaming behavior.
2. Test both keys privately. Compare answers on a reviewed set of prompts, including long inputs, refusals and tool boundaries. Verify the engine bills the same token units. [Measure both recipes](tuning.md) against your traffic and latency targets. Reserve enough capacity for rollback.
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
- The model name and account ID determine the group. Increasing the percentage includes the earlier group. Different replicas agree when they load the same catalog. Keep configuration changes short and drain old replicas. A request is sent once. The gateway never retries a partially generated answer on the other deployment.

## Promote or roll back

Increase the share only after both deployments meet your targets under comparable load. Pause if the sample is too small or traffic differs materially. Keep distributor approval separate.

For **promotion**, keep `--public-id support`, change the main deployment and key to `support-b` and `INFERIA_SERVING_B`, and remove all four candidate flags. This moves **every published audience**, including distributors. To keep the two audiences separate, leave the public candidate at 100% instead.

For **rollback**, restore the reviewed catalog for `support-a` with no candidate. Update and verify all replicas. Drain active streams before retiring a deployment or revoking its key. Switching is operator controlled. Compare usage after the change and retain both catalog versions with the release record.
