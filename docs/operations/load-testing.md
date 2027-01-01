# Measure streaming load

## Check a private chat deployment

Run the [site check](site.md) first. Reserve a staging deployment exclusively for the test. Agree on the rate, duration and limits with the site owner. Use synchronized clocks, include quota for every scheduled request and wait for prior usage to settle. This command sends real inference requests.

Set `INFERIA_API_KEY` to a temporary key scoped to the deployment and `INFERIA_REPORT_TOKEN` to a short-lived operator access token with `deployment:list` in the same organization. Both must stay valid until reporting finishes. Use the trusted private origin for both APIs. Supply synthetic prompts, one per line, in representative proportions. The test repeats them in order, which can increase cache hits.

```sh
python -m scripts.smoke.site_load --authorize-load \
  --origin https://inference.example.internal --deployment-id "$DEPLOYMENT_ID" \
  --model support-chat --prompts prompts.txt --max-tokens 256 \
  --rps 5 --seconds 300 --concurrency 32 --min-success-pct 99.9 \
  --p99-ms 500 --p99-latency-ms 8000 --p95-tpot-ms 40 > result.json
```

These example limits schedule 1,500 streams. Exit code 0 requires **every arrival sent**, at least 100 successful replies, the requested success rate (default 100%) and all timing and usage checks. Inspect `checks` and `errors` in the JSON. The report excludes keys, prompts and replies. Revoke test credentials afterwards.

- First text and completion deadlines run from scheduled arrival. Time per output token is measured from first text through stream close, divided by completion tokens minus one. A p95 limit of 40 ms requires at least 95% of measured replies to reach 25 tokens/s. `output_tokens_per_second` counts all successful output tokens over the entire run including drain.
- Use plain streaming chat with a final `stop`, exact usage and at least two output tokens. Increase `--min-output-tokens` for longer workloads. Truncation, reported reasoning tokens, malformed streams and missing usage fail the check. Raise `--timeout` for long replies and use `--ca-file` for private TLS.
- The gateway's successful request, timing sample and token totals must match the client. Requests rejected before logging still reduce the client success rate. Allow for reporting lag with `--settle-seconds` (default 5). Separately verify output quality, customer charges and [recovery under failure](acceptance.md).

### Find a rate for the capacity planner

First [check answers](quality.md) on the same model. Reserve one replica, hold scaling fixed and use the same credentials as above. Confirm the total request budget before starting. This example schedules up to 6,000 requests across six runs.

```sh
python -m scripts.smoke.site_load --authorize-load \
  --origin https://inference.example.internal --deployment-id "$DEPLOYMENT_ID" \
  --model support-chat --prompts prompts.txt --max-tokens 256 \
  --rates 5,10,15 --seconds 100 --repeats 2 --concurrency 64 \
  --p99-ms 500 --p99-latency-ms 8000 --p95-tpot-ms 40 > rates.json
```

- Each rate runs twice before the next increase. The first miss stops the test with a nonzero exit code. `highest_passed_rps` is the highest rate that passed every repeat. A reporting or setup error can invalidate the whole test.
- Each scheduled request takes the next prompt in the file across all runs, wrapping at the end. To avoid artificially high cache reuse, supply 6,000 distinct prompts for this example. For a shared customer prefix, preserve the actual mix. Use at least 100 requests per run, up to 32 runs and one day of scheduled traffic.
- `on_time` counts replies meeting the first text, completion and per-token limits **together**. Divide by elapsed time including the final streams to get `on_time_rps`. The report uses the lowest of those measurements at the highest passing rate.
- In **Capacity planner → Use a load test**, open `rates.json`. Check the site, model and limits before applying the result. The browser reads your local file and cannot verify where it came from. Only use it for the same hardware, workload and recipe. A whole fleet's result would overstate the speed of one replica.

Keep spare capacity. Recheck the full service at peak traffic and with a host offline before committing to a customer.

### If the site misses a target

Start with `scheduled`, `attempted` and `success`. If the client sends 57 of 104 requests and all 57 finish, the run still fails. Only 55% of the planned workload completed.

| Report | What to check |
| --- | --- |
| `client_capacity` | All client slots were busy. Compare stream duration with the arrival rate. At two requests per second and three seconds per stream, six slots are busy on average. Allow room for slower replies. |
| `scheduler_lag` | The generator missed a send time. Move it to a separate host and check CPU load before sizing the service. |
| `first_text` or `completion` fails | Check the queue, prompt length and engine timings. Compare the same workload directly on the engine and through the gateway. |
| `decode` fails | Check output speed as concurrency rises. Test another replica or recipe on the same workload. |
| `integrity`, `coverage` or `accounting` fails | Keep the deployment private. Check stream termination, final usage, other callers and reporting delays before repeating the run. |

Keep the original result. Change one setting per run, stay within the approved load and keep the time limits fixed. Repeat with the customer’s expected prompt and reply lengths before promising capacity.

## Measure an echo simulator

Use the [GPU-free serving lab](simulation.md) to create an isolated echo deployment and a scoped test key. The [probe](../../scripts/smoke/inference_load.py) checks each unique reply, stream termination and timing. It cannot measure GPU capacity, generated tokens per second or model quality.

Define the volume, time window and peak before picking a test rate. One million requests per day averages 11.57 requests/s. One billion per day averages about 11,574 requests/s. Neither figure tells you how many streams are open at once. Estimate steady concurrency from arrival rate multiplied by mean stream lifetime, then measure it under the actual prompt and output mix.

## Check one generator

With the lab running and `INFERIA_API_KEY` set in the local environment, start small.

```sh
uv run --no-sync python scripts/smoke/inference_load.py \
  --phases 5x5,10x10,5x5 --concurrency 16 --p99-ms 500
```

This sends 150 scheduled requests to the local gateway on `127.0.0.1:8000`. Supply `--port` for another local listener and `--model` for another echo deployment. Each phase specifies requests per second × seconds. The generator sets an arrival schedule independently of response speed, drains outstanding work at the end of the phase, then starts a fresh clock and counters. It keeps the HTTP connection pool warm across phases.

Every stream must echo the unique prompt and finish with one `[DONE]`. The probe asks for at most 32 output tokens and uncompressed data. It limits each response to 128 KiB, the HTTP timeout to 12 seconds per operation and the entire request to 15 seconds. These limits suit the echo fixture.

## Test an authorized HTTPS simulator

Use only infrastructure you control and have approval to test. Confirm the target, rate ceiling, quota, stop conditions and time window with the operator. Isolate synthetic traffic from customer traffic. Scope the key to the echo deployment and budget for one additional preflight request per remote generator.

```sh
uv run --no-sync python scripts/smoke/inference_load.py \
  --simulator-url https://fixture.example.com/inf --authorize-remote-simulator \
  --phases 5x5,10x10,5x5 --concurrency 16 --p99-ms 500 \
  --run-id staging-check-01 --generator-id a --report a.jsonl
```

Replace the example URL with the approved gateway base ending in `/inf`, or an HTTPS origin for a direct simulator. The probe appends `/v1/chat/completions`. It verifies TLS, ignores proxy environment variables, rejects redirects and checks a fresh nonce before starting measured traffic. For a private certificate authority, pass `--ca-file /path/to/ca.pem`. Credentials belong in the environment. Reports contain the run, generator and model identifiers, timing histograms and counts. Use nonsensitive identifiers and a fresh output file.

## Combine independent generators

Synchronize generator clocks and use the same model, run ID, phase count, durations and threshold. Start them together within the approved window, splitting the total rate budget between generators. Give each generator a unique ID, scoped key and report file. If one generator is overloaded, reduce its share. Monitor scheduling lag, CPU, memory, socket pressure, gateway queues and database pool usage throughout the run.

Merge the completed JSONL files locally. This command needs no API key or network access.

```sh
uv run --no-sync python scripts/smoke/inference_load.py --merge a.jsonl b.jsonl
```

The merger adds histogram counts before computing percentiles. It rejects duplicate generator IDs, missing phases and incompatible run parameters. `start_skew_ms` measures the difference between the earliest and latest phase start. `target_rps` adds the configured rates. `completed_rps` divides successful streams by the wall-clock span from the earliest start to the last completion, including any start skew and drain time. The sum of per-generator peaks is an upper bound on simultaneous requests. Confirm all expected generator files are present and check the exit code before accepting a result.

## Interpret a phase

| Field | Meaning |
| --- | --- |
| `scheduled`, `attempted`, `success` | Planned arrivals, requests actually attempted and validated streams. |
| `dropped` | Unsent arrivals. These are already included in `errors` under `client_capacity` or `scheduler_lag`. |
| `client_lag_ms` | Dispatch delay for attempted requests. |
| `scheduler_max_lag_ms` | Worst observed delay, including a stall that skipped one or more arrivals. Expired slots are discarded in one step to avoid a catch-up burst. |
| `ttft_ms`, `end_to_end_ms` | First nonempty text and stream completion for successful requests, both measured from scheduled arrival. |
| `peak_outstanding` | Maximum outstanding tasks on one generator. `--concurrency` caps these tasks and the HTTP connections. |

The probe retains fixed error categories and sparse histograms instead of storing an observation for every request. Histogram upper bounds have microsecond resolution at low values and less than 0.2% relative spacing at larger values. Values display in milliseconds to two decimal places. The configured threshold has its own bucket boundary.

A phase fails on any drop, request failure or missed p99 first-token limit. The probe still runs later phases to measure recovery. A merged run also fails if any generator fails a phase. Compare the final counts with gateway logs, usage records and billing totals before drawing conclusions about reliability. Revoke the simulator keys when the run ends.
