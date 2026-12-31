# Measure streaming load against a simulator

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
