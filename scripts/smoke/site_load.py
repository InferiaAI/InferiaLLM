"""Check one isolated private chat deployment under scheduled load and reconcile usage."""

import argparse
import asyncio
from copy import copy
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import ssl
import time
from uuid import UUID

import httpx

from . import inference_load as load
from .site import SiteError, _origin


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add = parser.add_argument
    add(
        "--authorize-load",
        action="store_true",
        required=True,
        help="confirm permission to test this isolated deployment at the chosen rate",
    )
    add("--origin", required=True, help="trusted private web origin")
    add("--ca-file", type=Path)
    add("--deployment-id", type=UUID, required=True)
    add("--model", required=True, help="deployment name")
    add("--prompts", type=Path, required=True, help="one synthetic prompt per line")
    rates = parser.add_mutually_exclusive_group(required=True)
    rates.add_argument("--rps", type=int, help="one test at a fixed rate")
    rates.add_argument("--rates", help="increasing requests/s, e.g. 2,3,4")
    add("--repeats", type=int, default=1, help="checks at each rate with --rates")
    add("--seconds", type=int, required=True)
    add("--concurrency", type=int, required=True)
    add("--max-tokens", type=int, required=True)
    add("--min-output-tokens", type=int, default=2)
    add("--min-success-pct", type=float, default=100)
    add("--p99-ms", type=int, required=True, help="first text deadline")
    add("--p99-latency-ms", type=int, required=True, help="stream completion deadline")
    add(
        "--p95-tpot-ms",
        type=int,
        required=True,
        help="time per output token after first text",
    )
    add("--timeout", type=int, default=60, help="deadline per request, in seconds")
    add("--settle-seconds", type=int, default=5, help="wait for usage records")
    args = parser.parse_args(argv)
    if args.rates is not None:
        try:
            args.rates = [int(value) for value in args.rates.split(",")]
        except ValueError:
            parser.error("use comma-separated whole rates, e.g. 2,3,4")
        if args.rates != sorted(set(args.rates)):
            parser.error("rates must increase without duplicates")
    elif args.repeats != 1:
        parser.error("use --rates to repeat a measurement")
    plan = args.rates or [args.rps]
    runs = len(plan) * args.repeats
    if not (
        1 <= runs <= 32
        and 1 <= args.seconds * runs <= 86400
        and 1 <= plan[0] <= plan[-1] <= 10000
        and plan[0] * args.seconds >= 100
    ):
        parser.error(
            "use 1–10000 requests/s, at least 100 requests per run, "
            "up to 32 runs and one day of scheduled load"
        )
    if (
        not 1 <= args.concurrency <= 10000
        or not 2 <= args.min_output_tokens <= args.max_tokens <= 2048
    ):
        parser.error(
            "use concurrency 1–10000 and output bounds between 2 and 2048 tokens"
        )
    if not 0 < args.min_success_pct <= 100 or not 0 <= args.settle_seconds <= 300:
        parser.error(
            "use a positive success percentage up to 100 and a wait of 0–300 seconds"
        )
    if not (
        1 <= args.timeout <= 600
        and 0 < args.p99_ms <= args.p99_latency_ms <= args.timeout * 1000
        and 0 < args.p95_tpot_ms <= args.p99_latency_ms
    ):
        parser.error("use positive time limits within the 1–600 second timeout")
    return args


def credential(name):
    key = os.getenv(name, "")
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise SiteError(f"Set {name} to a temporary credential")
    return {"Authorization": "Bearer " + key}


async def totals(client, deployment_id, start):
    response = await client.get(
        "/api/management/insights/summary",
        params={
            "deployment_id": str(deployment_id),
            "start_time": start.isoformat(),
            "end_time": datetime.now(timezone.utc).isoformat(),
        },
        headers=credential("INFERIA_REPORT_TOKEN"),
    )
    if response.status_code != 200:
        raise SiteError(f"Usage query returned HTTP {response.status_code}")
    report = response.json()
    fields = (
        "requests",
        "successful_requests",
        "failed_requests",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
    )
    counts = {key: report["totals"][key] for key in fields}
    counts["ttft_samples"] = report["ttft_ms"]["samples"]
    counts["decode_samples"] = report["throughput"]["decode_samples"]
    if any(type(value) is not int or value < 0 for value in counts.values()):
        raise SiteError("Invalid usage counts")
    return counts


def read_prompts(args, scheduled):
    prompts = [
        s.strip()
        for s in args.prompts.read_text(encoding="utf-8").splitlines()
        if s.strip()
    ]
    if not args.model.strip() or not 1 <= len(prompts) <= scheduled:
        raise SiteError(
            f"Provide a deployment name and 1 to {scheduled} nonempty prompts"
        )
    return prompts


async def check(args, *, transport=None, prompts=None, offset=0):
    origin = _origin(args.origin)
    scheduled = args.seconds * args.rps
    if prompts is None:
        prompts = read_prompts(args, scheduled)
    headers = credential("INFERIA_API_KEY")
    prompt = output = on_time = 0
    tpot = load.Histogram()

    def measure(due, first, usage):
        nonlocal prompt, output, on_time
        if not isinstance(usage, dict):
            raise load.StreamError("missing_usage")
        sent, received, total = (
            usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        if (
            any(type(n) is not int or n <= 0 for n in (sent, received, total))
            or total != sent + received
            or received > args.max_tokens
        ):
            raise load.StreamError("invalid_usage")
        if received < args.min_output_tokens:
            raise load.StreamError("short_output")
        if (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"):
            raise load.StreamError("reasoning_unsupported")
        end = time.monotonic()
        per_token = (end - first) / (received - 1)
        tpot.record(per_token, args.p95_tpot_ms)
        if (
            (first - due) * 1000 <= args.p99_ms
            and (end - due) * 1000 <= args.p99_latency_ms
            and per_token * 1000 <= args.p95_tpot_ms
        ):
            on_time += 1
        prompt += sent
        output += received

    async def stream(index, due):
        return await load.attempt(
            client,
            args.model,
            prompts[(offset + index) % len(prompts)],
            max_tokens=args.max_tokens,
            measure=lambda first, usage: measure(due, first, usage),
            timeout=args.timeout,
        )

    verify = ssl.create_default_context(cafile=args.ca_file) if args.ca_file else True
    async with (
        httpx.AsyncClient(
            base_url=origin,
            trust_env=False,
            verify=verify,
            transport=transport,
            timeout=10,
            follow_redirects=False,
        ) as reports,
        httpx.AsyncClient(
            base_url=origin + "/inf",
            headers={**headers, "Accept-Encoding": "identity"},
            trust_env=False,
            follow_redirects=False,
            verify=verify,
            transport=transport,
            limits=httpx.Limits(max_connections=args.concurrency),
            timeout=args.timeout,
        ) as client,
    ):
        start = datetime.now(timezone.utc) - timedelta(seconds=5)
        if any((await totals(reports, args.deployment_id, start)).values()):
            raise SiteError("Deployment busy. Isolate it before testing")
        row, hist = await load.phase(
            client,
            args,
            args.rps,
            args.seconds,
            run_stream=stream,
            latency_ms=args.p99_latency_ms,
        )
        await asyncio.sleep(args.settle_seconds)
        usage = await totals(reports, args.deployment_id, start)

    success = row["success"]

    def within(samples, pct, ms):
        return (
            samples.total() == success > 0
            and sum(n for us, n in samples.items() if us > ms * 1000) * 100
            <= (100 - pct) * success
        )

    checks = {
        "schedule": row["scheduled"] == row["attempted"] == scheduled
        and row["elapsed_seconds"] >= args.seconds,
        "sample_size": success >= 100,
        "success": 100 * success / scheduled >= args.min_success_pct,
        # A request budget can tolerate transient errors. Never sign off on
        # a truncated reply, missing usage or an incompatible stream format.
        "integrity": row["errors"].keys()
        <= {
            "http_429",
            "http_500",
            "http_502",
            "http_503",
            "http_504",
            "client_capacity",
            "scheduler_lag",
            "timeout",
            "transport",
        },
        "first_text": within(hist["ttft_ms"], 99, args.p99_ms),
        "completion": within(hist["end_to_end_ms"], 99, args.p99_latency_ms),
        "decode": within(tpot, 95, args.p95_tpot_ms),
        "coverage": usage["decode_samples"] == usage["ttft_samples"] == success,
        "accounting": (
            usage["successful_requests"] == success
            and usage["requests"]
            == success + usage["failed_requests"]
            <= row["attempted"]
            and usage["prompt_tokens"] == prompt
            and usage["completion_tokens"] == output
            and usage["total_tokens"] == prompt + output
        ),
    }
    return {
        **row,
        "passed": all(checks.values()),
        "checks": checks,
        "deployment_id": str(args.deployment_id),
        "concurrency": args.concurrency,
        "prompts": len(prompts),
        "min_output_tokens": args.min_output_tokens,
        "max_tokens": args.max_tokens,
        "timeout_seconds": args.timeout,
        "tpot_ms": tpot.percentiles(),
        "on_time": on_time,
        "on_time_rps": math.floor(on_time * 1_000_000 / row["elapsed_seconds"])
        / 1_000_000,
        "output_tokens_per_second": round(output / row["elapsed_seconds"], 2),
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "gateway": usage,
        "p95_tpot_limit_ms": args.p95_tpot_ms,
        "p99_latency_limit_ms": args.p99_latency_ms,
        "min_success_pct": args.min_success_pct,
    }


async def run_plan(args, *, transport=None):
    """Keep the workload fixed and stop increasing load on the first miss."""
    if args.rates is None:
        return await check(args, transport=transport)
    trial = copy(args)
    total = sum(args.rates) * args.seconds * args.repeats
    prompts = read_prompts(args, total)
    offset = 0
    runs = []
    report = {
        "format": "inferia.load.v1",
        "deployment_id": str(args.deployment_id),
        "rates": args.rates,
        "repeats": args.repeats,
        "planned_requests": total,
        "prompt_lines": len(prompts),
        "runs": runs,
        "highest_passed_rps": None,
        "on_time_rps_floor": None,
        "passed": False,
    }
    for rate in args.rates:
        trial.rps = rate
        for _ in range(args.repeats):
            if runs:
                # The idle check looks back five seconds. Leave the previous
                # run outside that interval, even with a short reporting delay.
                await asyncio.sleep(max(0, 6 - args.settle_seconds))
            row = await check(trial, transport=transport, prompts=prompts, offset=offset)
            runs.append(row)
            if not row["passed"]:
                return report
            offset += rate * args.seconds
        report["highest_passed_rps"] = rate
        report["on_time_rps_floor"] = min(
            row["on_time_rps"] for row in runs[-args.repeats :]
        )
    report["passed"] = True
    return report


def main(argv=None):
    args = parse_args(argv)
    try:
        report = asyncio.run(run_plan(args))
    except SiteError as exc:
        report = {"passed": False, "error": str(exc)}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        httpx.HTTPError,
        httpx.InvalidURL,
    ):
        report = {
            "passed": False,
            "error": "Check private site, prompts, TLS, and usage access",
        }
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
