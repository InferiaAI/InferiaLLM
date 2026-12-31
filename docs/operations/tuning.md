# Choose a recipe on the target GPUs

The best measured recipe depends on the model, hardware, request mix and service objectives. [Compare runs](../../scripts/benchmarks/compare.py) ranks only the configurations you measured under one set of conditions. It runs offline with Python 3.11 or 3.12 and the standard library. It never deploys a winner.

## Plan the experiment

1. Pin the model and tokenizer snapshots, engine image digest, driver and recipe settings. Record GPU SKU, memory, partitioning, device count, host and interconnect. Use the same reserved devices and client path throughout. Keep other traffic off the test deployment.
2. Choose the workload from observed prompt and output lengths, arrival rate, concurrency, sampling and prefix reuse. Give each workload a stable ID. Keep cold starts, warm serving and long-context traffic in separate comparisons.
3. Decide the error fraction and p99 ceilings for time to first token (TTFT) and end-to-end latency before testing. Run a held-out correctness suite for each recipe. Use the fraction of checks passed, or a documented higher-is-better score in [0, 1]. Keep the suite revision, scoring code and threshold fixed. Include long-context retrieval, output validity and repetition checks where relevant.
4. Establish a control from the [engine configuration](../../src/orchestration/recipes/engines.yaml). Change one setting at a time. Give each configuration an immutable label tied to its complete launch command. Alternate control and candidate order on the same GPUs to expose thermal drift and interference. Repeat with the same set of at least three distinct seeds for every recipe.

## Compare the service with its engine

Run the same prompts, tokenizer, output limits and concurrency through the engine and through the private gateway. With a chat-compatible model, use the [vLLM benchmark client](https://docs.vllm.ai/en/v0.22.1/cli/bench/serve/) with `--backend openai-chat` at `/v1/chat/completions` directly and `/inf/v1/chat/completions` through InferiaLLM. Use the corresponding served name and credentials for each path. Compare tail time to first text, completion time, errors and throughput. A gateway test must include authentication, limits and stream handling.

Follow [Kubernetes GPU scheduling](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/) and check device health with [DCGM Exporter](https://docs.nvidia.com/datacenter/dcgm/latest/installation/install-dcgm-exporter.html) where supported. Verify slow loads with [startup and readiness probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/). Check placement after one server is lost. A [soft spread constraint](https://kubernetes.io/docs/concepts/scheduling-eviction/topology-spread-constraints/) cannot guarantee independent hosts. Measure [engine queueing](https://docs.vllm.ai/en/v0.22.1/usage/metrics/) alongside gateway rejections. For cache routing, compare repeated and unrelated prefixes. Worker affinity estimates reuse. Actual cache information requires a compatible [llm-d scheduler](https://llm-d.ai/docs/dev/architecture/router/scheduling) and configured engine events.

## Capture one result per recipe and seed

Use the [vLLM 0.22.1 benchmark client](https://docs.vllm.ai/en/v0.22.1/cli/bench/serve/) in a separate benchmark environment. Run the following shell function from the repository root against an isolated, authorized vLLM endpoint that serves streaming completions. The example uses synthetic prompts and a fixed output length for repeatable pressure. Replace the example lengths, rate, concurrency, warmup and objectives with values appropriate for your service. Also measure a representative prompt set with its own workload ID before rollout.

Set these values in the same shell before running the function.

| Variable | Value |
| --- | --- |
| `BASE_URL` | Server origin without `/v1`, for example `http://127.0.0.1:8000` for a local test server |
| `MODEL`, `REVISION` | Served model ID and immutable weights revision |
| `TOKENIZER` | Local path to the pinned tokenizer snapshot on the load generator |
| `GPU_SHAPE`, `GPU_COUNT` | Stable host and device description, and total physical GPUs serving the measured endpoint |
| `QUALITY_SUITE` | ID of the held-out suite and scorer revision |

```sh
TTFT_MS=500
LATENCY_MS=8000
MAX_ERRORS=0.001
MIN_QUALITY=0.95
RESULTS=$(mktemp -d)

bench_recipe() (
  set -eu
  recipe=$1
  seed=$2
  quality=$3
  version=$(python3 -c 'import importlib.metadata as m; print(m.version("vllm"))')
  test "$version" = 0.22.1
  test ! -e "$RESULTS/$recipe-$seed.bench.json"
  vllm bench serve --backend openai --base-url "$BASE_URL" --endpoint /v1/completions \
    --model "$MODEL" --tokenizer "$TOKENIZER" --label "$recipe" \
    --dataset-name random --random-input-len 512 --random-output-len 128 \
    --ignore-eos --seed "$seed" --num-warmups 10 --num-prompts 1000 \
    --request-rate 5 --max-concurrency 16 --burstiness 1 \
    --percentile-metrics ttft,e2el --metric-percentiles 99 \
    --goodput "ttft:$TTFT_MS" "e2el:$LATENCY_MS" \
    --save-result --result-dir "$RESULTS" --result-filename "$recipe-$seed.bench.json" \
    --metadata "bench_version=$version" "model_revision=$REVISION" \
      "gpu_shape=$GPU_SHAPE" "gpu_count=$GPU_COUNT" "seed=$seed" \
      "workload_id=random-512in-128out-ignore-eos-10warmups" \
      "quality_suite=$QUALITY_SUITE" "quality_score=$quality" \
      "slo_ttft_ms=$TTFT_MS" "slo_e2el_ms=$LATENCY_MS"
)
```

Start the control, verify its identity and readiness, then run `bench_recipe control 11 "$CONTROL_SCORE"` with its measured quality score. Switch to the candidate on the same devices and run `bench_recipe candidate 11 "$CANDIDATE_SCORE"`. Repeat with seeds 22 and 33, reversing the order for seed 22. The function measures the currently running endpoint. Changing the label alone does not change the deployment. Keep the raw files and the quality reports together.

```sh
python3 scripts/benchmarks/compare.py \
  --ttft-ms "$TTFT_MS" --latency-ms "$LATENCY_MS" \
  --max-error-rate "$MAX_ERRORS" --min-quality "$MIN_QUALITY" \
  "$RESULTS"/*.bench.json
```

The [pinned client](https://github.com/vllm-project/vllm/blob/v0.22.1/vllm/benchmarks/serve.py) counts a successful request toward `request_goodput` only if it meets **both** per-request time limits. It reports that rate in requests per second. Its p99 values describe successful requests. The separate error check uses `failed / num_prompts`. The client omits the goodput thresholds and much of the environment from the JSON, so the function includes them in `--metadata`. The comparator trusts those declarations and the separately measured quality score. It cannot verify physical hardware or reconstruct different goodput limits from percentiles. Rerun to change those limits.

## Interpret the report

- A recipe must pass every repeat. Each repeat needs at least 100 completions, positive goodput, sufficient quality, and error rate and p99 times at or below their ceilings. Use many more requests for a stable tail estimate.
- The ranking uses median qualifying requests per second per GPU across repeats. Exit code 0 identifies a unique leader. Code 1 means an exact tie or no passing recipe. Code 2 means invalid or mismatched evidence, including missing seeds, different traffic settings or inconsistent counts.
- Inspect the per-seed spread. If the apparent gain is small relative to run-to-run variation, gather more pairs. A low offered rate can make very different recipes look equal. Test a separate higher-load comparison within the service budget. Never pool rates or substitute [simulator results](load-testing.md) for GPU measurements.

## Tune the measured bottleneck

The [inference optimisation methodology](https://github.com/sybil-solutions/inference-optimisation-skill) motivates interleaving controls, checking quality and verifying the winning build under sustained load. For high TTFT, separate queue delay from prefill and test the batch token budget or chunked prefill. For slow decode, inspect per-token latency, memory bandwidth and interconnect traffic before varying parallelism. Test prefix caching on measured prefix reuse. Track KV occupancy, preemptions, memory headroom and failures during a sustained run. Retest the exact image from a clean restart, canary it and retain the previous recipe for rollback.

For images and video, compare like-for-like prompts, seeds, resolution, diffusion steps, guidance, frame count, frame rate and duration. Measure accepted images or clips per second per GPU, p99 job completion, peak memory and failures. Check fidelity and temporal consistency with a fixed evaluation set. This text comparator requires TTFT and does not score media jobs.

## Prepare a recipe for approval

In the InferiaLLM environment, validate a [candidate file](recipes.md) with `python -m orchestration.recipes.approved candidates.json`. Run the benchmark again using each candidate's printed digest as the label. Keep scaling fixed during the experiment. Provide the candidate file with the raw measurements.

```sh
python scripts/benchmarks/compare.py --candidates candidates.json \
  --ttft-ms "$TTFT_MS" --latency-ms "$LATENCY_MS" \
  --max-error-rate "$MAX_ERRORS" --min-quality "$MIN_QUALITY" \
  "$RESULTS"/*.bench.json > review.json
```

A unique passing winner produces a `proposal` in the report. All measured plans must match the declared model, immutable revision, GPU count, pool, provider and task. A changed candidate digest is rejected. Review the proposed settings and the measured hardware, then merge the approved entry into the site's catalog. Adding the evidence changes the publication digest. The tool has no authority to deploy a model or to verify that the supplied measurements came from the claimed devices.
