# Estimate inference capacity and request error budgets

[capacity.py](../../scripts/capacity.py) runs offline with the Python standard library. It emits JSON and generates no requests. Use one model, hardware configuration and traffic mix per run. A **cell** here means an independently operated stack with its own web processes, controller, PostgreSQL, Redis and model replicas. The tool assumes traffic can move evenly among surviving cells. It does not implement cross-cell routing or replicate accounts and balances.

## Compare daily volumes

These inputs are **hypothetical**. They illustrate the calculation and carry no performance guarantee. From the repository root, run

```sh
for n in 1000000 1000000000; do
  python3 scripts/capacity.py --requests "$n" --period-seconds 86400 \
    --peak-factor 2 --target-utilization 0.8 --success-slo 0.999 \
    --gateway-rps 100 --gateway-inflight 32 --mean-latency-seconds 2 \
    --cell-rps 80 --failed-cells 1 --db-budget 72 \
    --bytes-per-request 1024 --retention-days 30 \
    --prefill-tps 2000 --decode-tps 1000 --prompt-tokens 200 --output-tokens 100
done
```

| Estimate | One million per day | One billion per day |
| --- | ---: | ---: |
| Average requests/s | 11.57 | 11,574.07 |
| Peak requests/s | 23.15 | 23,148.15 |
| Cells required at peak | 1 | 362 |
| Provisioned cells including one spare | 2 | 363 |
| Web processes per cell | 2 | 5 |
| Model replicas per cell | 6 | 16 |
| Total web processes | 4 | 1,815 |
| Total GPUs at one per replica | 12 | 5,808 |
| Pooled database connections per cell with surge | 40 | 64 |
| Retained request data across fleet, GiB | 28.610 | 28,610.229 |
| Maximum failed requests per day at 99.9% success | 1,000 | 1,000,000 |

## Replace the example inputs

1. **Demand and SLO.** Divide requests by the period in seconds, then multiply by the observed peak-to-average ratio for a relevant burst window. Include retries in offered load. The error budget rounds down `requests × (1 − success SLO)`. Use a consistent request definition. If retries count differently in your customer SLO, calculate that budget separately.
2. **Gateway.** Measure one process under the intended mix of streams, requests, auth and policy checks. Use the lower of sustainable requests/s and the effective in-flight limit divided by mean time holding a slot. Here 32 slots at 2 seconds give 16 requests/s. Use the tighter of global and model admission limits. A mean cannot predict tail latency.
3. **Model.** Prefer measured mixed-workload throughput. Replace the four token inputs with `--replica-rps 5` for the same illustrative result. Otherwise the tool adds isolated service times on shared GPUs. Here `200 / 2000 + 100 / 1000 = 0.2` seconds of aggregate capacity per request. Decode rate means total generated tokens/s across the replica. Set `--gpus-per-replica` for sharding. Batching, cache hits, sequence lengths, phase overlap and KV memory can change the result substantially.
4. **Database and cells.** Supply the sustained end-to-end ceiling of a complete cell that still meets the target latency and error rate. The tool further caps throughput by the number of web processes allowed by the database budget. Defaults reserve 16 fixed connections and one surge process at eight connections each. Raise `--db-per-web` to 16 for the hosted pool with default web settings. Deduct draining processes, direct queries, maintenance and failover reserves before setting `--db-budget`. Peak demand divided by target utilization determines the required capacity. Round up cells, then web and model counts in each surviving cell. Add `--failed-cells` equally sized warm cells. Recheck shared dependencies and placement limits separately.
5. **Storage.** Measure bytes per request including indexes and copies. The estimate uses average demand over the retention window and peak demand for write bandwidth. Budget model weights, WAL, backups, compaction, unbalanced shards and growth separately.

Before committing capacity, [test representative load and failures](platform.md#set-capacity-and-service-targets). Confirm the exact per-cell configuration sustains the assumed rate with acceptable queueing, time to first token, stream completion, database and Redis behavior. The [Kubernetes control plane](control-plane.md) is a single-cell example. Controllers and cross-cell data consistency need independent recovery plans.

## Estimate capacity from available GPUs

Open **Capacity planner** at `/dashboard/capacity` with `deployment:list` permission. The calculation runs in the browser for a single model on identical hosts. It fits whole replicas on each host after setting aside the failure reserve. A host with eight GPUs can hold two three-GPU replicas. The two remaining GPUs are stranded for this workload.

Measure sustained successful requests per second for one replica at your latency target. Match the intended runtime, GPU layout, prompt and output lengths, cache behavior and streaming mix. The planner takes the lower of combined replica throughput and the optional measured limit of the entire gateway, then applies target utilization once. A blank gateway field gives a model-only estimate.

**Load 800-GPU example** uses hypothetical inputs. Reserving five of 100 eight-GPU hosts leaves 760 GPUs for 190 four-GPU replicas. At 2.5 requests/s each they offer 475 requests/s. A gateway limit of 400 requests/s and 80% utilization give a planning rate of 320 requests/s. At three requests per active user per minute this corresponds to 6,400 active users in the peak minute. Measure simultaneous streams and registered account counts separately. Validate the workload, shared dependencies and failure scenario before allocating capacity.

### Check whether chat prices cover your costs

Expand **Daily costs and revenue** in the planner. The calculation runs in your browser. It does not read accounts or change the [published price](../../plugins/hosted/README.md).

1. Enter your cost in USD for one GPU-hour. Divide total daily expenses by **all GPUs × 24**, including idle, reserved and stranded devices. Include rent or depreciation, electricity, networking and any other expenses you want to recover.
2. Enter average billable requests per second across the whole day, including quiet hours. Sales are capped at the peak estimate above. Averages can conceal bursts that exceed available capacity.
3. Enter typical billed input and output token counts per request and your two prices per million tokens. Use the same mix as the throughput test. Each request combines both prices and rounds up once to a millionth of a dollar, matching [hosted chat billing](../../plugins/hosted/inferia_hosted/offer.py).

For the hypothetical 800-GPU example, 19,200 GPU-hours at $1.80 cost $34,560 a day. Each 1,000-token prompt at $1 per million and 250-token reply at $6 per million earns $0.0025. At 192 requests/s, that gives $41,472 in daily revenue and $6,912 above the costs entered.

**Break-even share of peak** divides daily cost by revenue at the planned rate for 24 hours. Here it takes 160 requests/s, or 50% of the planned 320 requests/s. The threshold rounds up to the next 0.01 percentage point. If even continuous peak sales fall short, the planner reports **Out of reach**.

**Cost per 1M total tokens** divides fleet cost by the millions of input and output tokens served. With no sales, the fleet still costs money and there is no unit cost to report. Actual margins depend on the traffic mix, credits, discounts, fees and expenses. Check the ledger and invoices before quoting a customer.
