"""Rank paired vLLM bench serve results. See docs/operations/tuning.md."""

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def number(value, key, *, positive=False, fraction=False, integer=False):
    """vLLM writes benchmark metrics as numbers and --metadata as strings."""
    try:
        if isinstance(value, bool):
            raise ValueError
        n = float(value)
        valid = math.isfinite(n) and (n > 0 if positive else n >= 0)
        if not valid or (fraction and n > 1) or (integer and not n.is_integer()):
            raise ValueError
        return int(n) if integer else n
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"invalid {key}") from None


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field {key}")
        result[key] = value
    return result


def read_run(path, limits):
    with path.open(encoding="utf-8") as source:
        row = json.load(source, object_pairs_hook=unique_fields)
    if not isinstance(row, dict):
        raise ValueError("expected one benchmark JSON object")
    if "ramp_up_strategy" in row:
        raise ValueError("run separate comparisons at each fixed load")

    def label(key):
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"missing or empty {key}")
        return value.strip()

    def metric(key, **options):
        return number(row.get(key), key, **options)

    recipe = label("label")
    seed = metric("seed", integer=True)
    match = {
        key: label(key)
        for key in (
            "model_id",
            "model_revision",
            "tokenizer_id",
            "gpu_shape",
            "workload_id",
            "quality_suite",
            "backend",
            "bench_version",
        )
    }
    if match["model_revision"].lower() in {"main", "master", "latest", "head"}:
        raise ValueError("pin model_revision to an immutable snapshot")
    for key in ("gpu_count", "num_prompts", "max_concurrency"):
        match[key] = metric(key, integer=True, positive=True)
    match["request_rate"] = (
        "inf"
        if row.get("request_rate") == "inf"
        else metric("request_rate", positive=True)
    )
    match["burstiness"] = metric("burstiness", positive=True)
    # vLLM records the computed joint goodput, but omits the SLO arguments.
    # Require the same thresholds to have been recorded as metadata.
    for key in ("slo_ttft_ms", "slo_e2el_ms"):
        if metric(key, positive=True) != limits[key]:
            raise ValueError(f"{key} does not match the requested goodput limit")

    completed = metric("completed", integer=True)
    failed = metric("failed", integer=True)
    if completed + failed != match["num_prompts"]:
        raise ValueError("completed + failed must equal num_prompts")
    seconds = metric("duration", positive=True)
    goodput = metric("request_goodput")
    good = goodput * seconds
    if (
        not math.isfinite(good)
        or round(good) > completed
        or abs(good - round(good)) > 1e-5
    ):
        raise ValueError("request_goodput is inconsistent with duration and completed")
    ttft = metric("p99_ttft_ms")
    latency = metric("p99_e2el_ms")
    if latency < ttft or (completed and not ttft):
        raise ValueError(
            "invalid p99 times, use streaming and report both ttft and e2el"
        )
    quality = metric("quality_score", fraction=True)
    errors = failed / match["num_prompts"]
    reasons = []
    if completed < 100:
        reasons.append("fewer than 100 successes for p99")
    if not round(good):
        reasons.append("zero goodput")
    if quality < limits["min_quality"]:
        reasons.append("quality")
    if errors > limits["max_error_rate"]:
        reasons.append("error rate")
    if ttft > limits["slo_ttft_ms"]:
        reasons.append("p99 TTFT")
    if latency > limits["slo_e2el_ms"]:
        reasons.append("p99 latency")
    return (
        recipe,
        seed,
        match,
        {
            "seed": seed,
            "good_requests_s_gpu": goodput / match["gpu_count"],
            "quality": quality,
            "error_rate": errors,
            "p99_ttft_ms": ttft,
            "p99_e2el_ms": latency,
            "failed_checks": reasons,
        },
    )


def compare(paths, limits):
    runs = defaultdict(dict)
    reference = None
    for path in paths:
        try:
            recipe, seed, match, result = read_run(path, limits)
            if reference is None:
                reference = match
            mismatch = [key for key in reference if match[key] != reference[key]]
            if mismatch:
                raise ValueError("mismatched " + ", ".join(mismatch))
            if seed in runs[recipe]:
                raise ValueError(f"duplicate seed {seed} for {recipe}")
            runs[recipe][seed] = result
        except (ValueError, OSError) as exc:
            raise ValueError(f"{path}: {exc}") from exc

    if len(runs) < 2:
        raise ValueError("provide at least two distinct recipe labels")
    seeds = sorted(next(iter(runs.values())))
    if len(seeds) < 3 or any(sorted(group) != seeds for group in runs.values()):
        raise ValueError(
            "every recipe needs the same set of at least three distinct seeds"
        )

    rankings = []
    for label, group in runs.items():
        repeats = [group[seed] for seed in seeds]
        rankings.append(
            {
                "recipe": label,
                "passed": all(not run["failed_checks"] for run in repeats),
                "median_good_requests_s_gpu": statistics.median(
                    run["good_requests_s_gpu"] for run in repeats
                ),
                "runs": repeats,
            }
        )
    rankings.sort(
        key=lambda r: (not r["passed"], -r["median_good_requests_s_gpu"], r["recipe"])
    )
    leaders = [
        r["recipe"]
        for r in rankings
        if r["passed"]
        and r["median_good_requests_s_gpu"] == rankings[0]["median_good_requests_s_gpu"]
    ]
    return {
        "winner": leaders[0] if len(leaders) == 1 else None,
        "outcome": "ranked"
        if len(leaders) == 1
        else "tie"
        if leaders
        else "none passed",
        "conditions": reference,
        "limits": limits,
        "recipes": rankings,
    }


def propose(report, catalog):
    """Match every benchmark label to a specific candidate before proposing a launch."""
    by_digest = {r.digest: r for r in catalog.recipes}
    if not report["winner"]:
        return None
    conditions = report["conditions"]
    winner = by_digest.get(report["winner"])
    if not winner:
        raise ValueError("winner does not match a candidate digest")
    for group in report["recipes"]:
        candidate = by_digest.get(group["recipe"])
        if (
            not candidate
            or not candidate.pinned_weights
            or (
                candidate.model != conditions["model_id"]
                or candidate.revision != conditions["model_revision"]
                or candidate.gpu_per_replica != conditions["gpu_count"]
                or candidate.pool_id != winner.pool_id
                or candidate.provider != winner.provider
                or candidate.model_type != winner.model_type
                or candidate.autoscaling is not None
            )
        ):
            raise ValueError("benchmark conditions do not match the candidate plans")
    rate = report["recipes"][0]["median_good_requests_s_gpu"]
    limits = report["limits"]
    evidence = (
        f"{rate:.4g} requests/s/GPU within targets on {conditions['gpu_shape']}. "
        f"First token ≤ {limits['slo_ttft_ms']:g} ms, total ≤ {limits['slo_e2el_ms']:g} ms. "
        f"Workload {conditions['workload_id']}."
    )
    proposal = winner.model_dump(mode="json", exclude_none=True)
    proposal["evidence"] = evidence
    return {
        "version": 1,
        "recipes": [
            type(winner)
            .model_validate(proposal)
            .model_dump(mode="json", exclude_none=True)
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidates",
        type=Path,
        help="Match benchmark labels to candidate digests and include a draft for review",
    )
    parser.add_argument(
        "--ttft-ms", required=True, help="p99 and request TTFT ceiling, milliseconds"
    )
    parser.add_argument(
        "--latency-ms",
        required=True,
        help="p99 and request end-to-end ceiling, milliseconds",
    )
    parser.add_argument(
        "--max-error-rate",
        required=True,
        help="maximum fraction of failed requests (0–1)",
    )
    parser.add_argument(
        "--min-quality", required=True, help="minimum held-out quality score (0–1)"
    )
    parser.add_argument(
        "results",
        type=Path,
        nargs="+",
        help="one bench serve JSON file per recipe and seed",
    )
    args = parser.parse_args(argv)
    try:
        limits = {
            "slo_ttft_ms": number(args.ttft_ms, "--ttft-ms", positive=True),
            "slo_e2el_ms": number(args.latency_ms, "--latency-ms", positive=True),
            "max_error_rate": number(
                args.max_error_rate, "--max-error-rate", fraction=True
            ),
            "min_quality": number(args.min_quality, "--min-quality", fraction=True),
        }
        report = compare(args.results, limits)
        if args.candidates:
            try:
                from orchestration.recipes.approved import read_catalog
            except ImportError:
                parser.error("--candidates requires the InferiaLLM environment")
            report["proposal"] = propose(report, read_catalog(args.candidates))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False, indent=2))
    return 0 if report["winner"] else 1


if __name__ == "__main__":
    sys.exit(main())
