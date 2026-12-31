#!/usr/bin/env python3
"""Estimate a homogeneous inference fleet from measured limits. Generates no traffic."""
import argparse
import json
from fractions import Fraction
from math import ceil


def decimal(text):
    if not text.replace(".", "", 1).isdigit():
        raise argparse.ArgumentTypeError("expected a nonnegative decimal")
    return Fraction(text)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add = parser.add_argument
    add("--requests", type=int, required=True)
    add("--period-seconds", type=int, required=True)
    add("--peak-factor", type=decimal, required=True, help="peak RPS divided by average RPS")
    add("--target-utilization", type=decimal, required=True, help="fraction in (0, 1]")
    add("--success-slo", type=decimal, default=Fraction(999, 1000), help="request success fraction")
    add("--gateway-rps", type=decimal, required=True, help="sustained per web process")
    add("--gateway-inflight", type=int, required=True, help="admitted requests per web process")
    add("--mean-latency-seconds", type=decimal, required=True, help="mean time holding a slot, including streaming")
    add("--cell-rps", type=decimal, required=True, help="measured limit of one independent serving stack")
    add("--failed-cells", type=int, default=0, help="whole cells to tolerate losing at peak")
    add("--db-budget", type=int, required=True, help="pooled connections available per cell")
    add("--db-per-web", type=int, default=8)
    add("--db-fixed", type=int, default=16, help="non-web pooled connections per cell")
    add("--web-surge", type=int, default=1, help="additional web processes during rollout")
    add("--bytes-per-request", type=int, required=True, help="measured retained bytes including indexes and copies")
    add("--retention-days", type=int, default=30)
    add("--gpus-per-replica", type=int, default=1)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replica-rps", type=decimal, help="measured requests/s for the target mix")
    mode.add_argument("--prefill-tps", type=decimal, help="isolated prefill tokens/s per replica")
    add("--decode-tps", type=decimal, help="isolated aggregate decode tokens/s per replica")
    add("--prompt-tokens", type=decimal, help="mean input tokens per request")
    add("--output-tokens", type=decimal, help="mean generated tokens per request")
    args = parser.parse_args(argv)
    for key, value in vars(args).items():
        if value is None:
            continue
        option = "--" + key.replace("_", "-")
        if key in {"failed_cells", "web_surge", "db_fixed", "bytes_per_request"}:
            if value < 0:
                parser.error(f"{option} cannot be negative")
        elif value <= 0:
            parser.error(f"{option} must be positive")
    if args.peak_factor < 1 or max(args.target_utilization, args.success_slo) > 1:
        parser.error("peak factor must be >= 1 and utilization and success fractions <= 1")
    tokens = (args.decode_tps, args.prompt_tokens, args.output_tokens)
    if any((item is None) != (args.prefill_tps is None) for item in tokens):
        parser.error("use --replica-rps alone or provide all four token inputs")
    if args.db_fixed + (args.web_surge + 1) * args.db_per_web > args.db_budget:
        parser.error("database budget cannot fit a single gateway plus rollout surge")
    return args


def estimate(a):
    # Keep rates exact until after all provisioning decisions, including at
    # integer boundaries and when a request SLO leaves a fractional error.
    average = Fraction(a.requests, a.period_seconds)
    peak = average * a.peak_factor
    design = peak / a.target_utilization
    gateway = min(a.gateway_rps, a.gateway_inflight / a.mean_latency_seconds)
    web_limit = (a.db_budget - a.db_fixed) // a.db_per_web - a.web_surge
    effective_cell = min(a.cell_rps, web_limit * gateway)
    survivors = ceil(design / effective_cell)
    provisioned = survivors + a.failed_cells
    per_cell = design / survivors
    web = ceil(per_cell / gateway)

    model_rate = a.replica_rps
    token_rates = {}
    if model_rate is None:
        # Shared GPUs, serial phase service demand. Prefer measured mixed RPS.
        model_rate = 1 / (a.prompt_tokens / a.prefill_tps + a.output_tokens / a.decode_tps)
        token_rates = {
            "peak_prefill_tokens_per_second": ceil(peak * a.prompt_tokens),
            "peak_decode_tokens_per_second": ceil(peak * a.output_tokens),
        }
    replicas = ceil(per_cell / model_rate)
    retained = ceil(average * 86400 * a.retention_days) * a.bytes_per_request
    return {
        "estimate": "Planning arithmetic only. Validate with load and failover tests.",
        "average_rps": float(average),
        "peak_rps": float(peak),
        "mean_inflight_at_peak": ceil(peak * a.mean_latency_seconds),
        "allowed_failed_requests_per_period": int(a.requests * (1 - a.success_slo)),
        "effective_gateway_rps": float(gateway),
        "effective_cell_rps": float(effective_cell),
        "replica_rps": float(model_rate),
        **token_rates,
        "surviving_cells_required": survivors,
        "provisioned_cells": provisioned,
        "web_processes_per_cell": web,
        "model_replicas_per_cell": replicas,
        "db_connections_per_cell_with_surge": a.db_fixed + (web + a.web_surge) * a.db_per_web,
        "total_web_processes": web * provisioned,
        "total_model_replicas": replicas * provisioned,
        "total_gpus": replicas * a.gpus_per_replica * provisioned,
        "retained_bytes": retained,
        "retained_gib": round(retained / 2**30, 3),
        "peak_write_bytes_per_second": ceil(peak * a.bytes_per_request),
    }


if __name__ == "__main__":
    print(json.dumps(estimate(arguments()), indent=2))
