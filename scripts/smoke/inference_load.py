"""Measure an InferiaLLM streaming echo simulator with open-loop arrivals.

Each phase is requests per second x seconds. The default is a local fixture.
Remote measurements require explicit permission and a verified HTTPS endpoint.
Use --report for mergeable phase histograms or --merge for offline analysis.
"""

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
from itertools import zip_longest
import json
import math
import os
from pathlib import Path
import secrets
import ssl
import sys
import time
from urllib.parse import urlsplit

import httpx


METRICS = ("ttft_ms", "end_to_end_ms", "client_lag_ms")
MAX_STREAM_BYTES = 128 * 1024
MAX_US = (1 << 63) - 1


class Histogram(Counter):
    """Sparse upper bounds in microseconds, keeping ten significant bits."""

    def record(self, seconds, threshold_ms=None):
        us = max(0, min(MAX_US, math.ceil(seconds * 1_000_000)))
        width = 1 << max(0, us.bit_length() - 10)
        upper = ((us + width - 1) // width) * width
        # Split a bucket crossing the acceptance boundary so that quantization
        # cannot change a pass into a failure.
        if threshold_ms and us <= threshold_ms * 1000 < upper:
            upper = threshold_ms * 1000
        self[upper] += 1

    def percentiles(self):
        result = {}
        total = self.total()
        seen = 0
        for upper, count in sorted(self.items()):
            seen += count
            for pct in (50, 95, 99):
                if 100 * seen >= total * pct:
                    result.setdefault(f"p{pct}", round(upper / 1000, 2))
        return result


class StreamError(Exception):
    """A fixed error category. Never include response text or credentials."""


async def lines(response, *, max_bytes=MAX_STREAM_BYTES):
    # aiter_lines alone can buffer an arbitrarily long unterminated line.
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise StreamError("unexpected_encoding")
    remaining = max_bytes
    tail = b""
    async for chunk in response.aiter_bytes():
        remaining -= len(chunk)
        if remaining < 0:
            raise StreamError("oversized_stream")
        parts = (tail + chunk).split(b"\n")
        tail = parts.pop()
        for part in parts:
            yield part
    if tail:
        yield tail


async def request(
    client, model, message, *, max_tokens=32, measure=None, verify_echo=False
):
    first = None
    done = False
    finished = False
    usage = None
    content = []
    payload = {
        "model": model,
        "stream": True,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": message}],
    }
    if measure is not None:
        payload["stream_options"] = {"include_usage": True}
    async with client.stream("POST", "/v1/chat/completions", json=payload) as response:
        if response.status_code != 200:
            code = response.status_code
            raise StreamError(f"http_{code}" if 100 <= code <= 599 else "http_other")
        # Allow frame overhead for longer site workloads. The echo probe keeps
        # its original limit, and even a 2,048-token trial has a 2 MiB ceiling.
        budget = (
            max(MAX_STREAM_BYTES, max_tokens * 1024) if measure else MAX_STREAM_BYTES
        )
        async for line in lines(response, max_bytes=budget):
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if done:
                raise StreamError("data_after_done")
            if data == b"[DONE]":
                done = True
                continue  # Drain to EOF before returning the connection to the pool.
            event = json.loads(data)
            if "error" in event:
                raise StreamError("stream_error")
            if measure is not None and event.get("usage") is not None:
                if usage is not None:
                    raise StreamError("duplicate_usage")
                usage = event["usage"]
            for choice in event.get("choices", []):
                if measure is not None:
                    if (
                        finished
                        or choice.get("index", 0) != 0
                        or choice.get("finish_reason") not in (None, "stop")
                    ):
                        raise StreamError("unexpected_finish")
                    if choice["delta"].get("reasoning_content") or choice["delta"].get(
                        "reasoning"
                    ):
                        raise StreamError("reasoning_unsupported")
                    finished = choice.get("finish_reason") == "stop"
                token = choice["delta"].get("content")
                if token:
                    if not isinstance(token, str):
                        raise StreamError("invalid_event")
                    if first is None:
                        first = time.monotonic()
                    content.append(token)
    text = "".join(content).strip()
    if not done or first is None or not text:
        raise StreamError("incomplete")
    if (measure is None or verify_echo) and text != message:
        raise StreamError("echo_mismatch")
    if measure is not None:
        if not finished:
            raise StreamError("incomplete")
        measure(first, usage)
    return first


async def attempt(client, model, message, *, timeout=15, **options):
    try:
        async with asyncio.timeout(timeout):
            return await request(client, model, message, **options), None
    except StreamError as exc:
        return None, str(exc)
    except (httpx.TimeoutException, TimeoutError):
        return None, "timeout"
    except httpx.HTTPError:
        return None, "transport"
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
        return None, "invalid_event"


def passes(row, ttft):
    limit = row["p99_limit_ms"]
    slow = sum(n for us, n in ttft.items() if limit and us > limit * 1000)
    return ttft.total() == row["scheduled"] and slow * 100 <= row["scheduled"]


def summarize(row, histograms):
    success = histograms["ttft_ms"].total()
    errors = row["errors"]
    dropped = errors.get("client_capacity", 0) + errors.get("scheduler_lag", 0)
    return {
        **row,
        "success": success,
        "attempted": row["scheduled"] - dropped,
        "dropped": dropped,
        "completed_rps": round(success / row["elapsed_seconds"], 2),
        **{key: samples.percentiles() for key, samples in histograms.items()},
        "passed": passes(row, histograms["ttft_ms"]),
    }


async def phase(
    client,
    args,
    rate,
    duration,
    *,
    now=time.monotonic,
    sleep=asyncio.sleep,
    run_stream=None,
    latency_ms=None,
):
    errors = Counter()
    histograms = {key: Histogram() for key in METRICS}
    outstanding = peak = 0
    scheduled = rate * duration
    nonce = secrets.token_hex(8)
    worst_lag = 0.0

    async def probe(index, due):
        nonlocal outstanding, worst_lag
        try:
            lag = max(0.0, now() - due)
            worst_lag = max(worst_lag, lag)
            if lag >= 1 / rate:
                errors["scheduler_lag"] += 1
                return
            histograms["client_lag_ms"].record(lag)
            if run_stream is None:
                message = f"Please echo this unique request from Inferia {nonce} number {index}"
                first, error = await attempt(client, args.model, message)
            else:
                first, error = await run_stream(index, due)
            if error:
                errors[error] += 1
                return
            histograms["ttft_ms"].record(first - due, args.p99_ms)
            histograms["end_to_end_ms"].record(now() - due, latency_ms)
        finally:
            outstanding -= 1

    wall_start = time.time()
    start = now()
    index = 0
    # TaskGroup releases completed tasks and cancels outstanding work on exit
    # from an unexpected exception. There is no queue of unsent requests.
    async with asyncio.TaskGroup() as tasks:
        while index < scheduled:
            due = start + index / rate
            await sleep(max(0.0, due - now()))
            current = now()
            worst_lag = max(worst_lag, current - due)
            # Skip expired slots in one step, even after a long machine pause.
            latest = min(scheduled, int((current - start) * rate))
            if latest > index:
                errors["scheduler_lag"] += latest - index
                index = latest
                if index == scheduled:
                    break
                due = start + index / rate
            if outstanding >= args.concurrency:
                errors["client_capacity"] += 1
            else:
                outstanding += 1
                peak = max(peak, outstanding)
                tasks.create_task(probe(index, due))
            index += 1
        await sleep(max(0.0, start + duration - now()))
    elapsed = max(duration, now() - start)
    result = summarize(
        {
            "target_rps": rate,
            "seconds": duration,
            "scheduled": scheduled,
            "errors": errors,
            "peak_outstanding": peak,
            "scheduler_max_lag_ms": round(worst_lag * 1000, 2),
            "started_unix": wall_start,
            "elapsed_seconds": elapsed,
            "p99_limit_ms": args.p99_ms,
        },
        histograms,
    )
    return result, histograms


def merge_phase(rows):
    """Pool sample counts and use the complete wall-clock span of all shards."""
    reference = rows[0]
    if len({r["generator_id"] for r in rows}) != len(rows):
        raise ValueError("Repeated generator ID")
    fields = ("run_id", "model", "phase", "phase_count", "seconds", "p99_limit_ms")
    if any(row[k] != reference[k] for row in rows for k in fields):
        raise ValueError(
            "Reports must describe the same run, model, phase and threshold"
        )
    totals = {name: Histogram() for name in METRICS}
    errors = Counter()
    for row in rows:
        for name in METRICS:
            bins = Histogram({int(k): n for k, n in row["histograms_us"][name].items()})
            expected = row["attempted"] if name == "client_lag_ms" else row["success"]
            if bins.total() != expected or any(
                key < 0 or type(n) is not int or n <= 0 for key, n in bins.items()
            ):
                raise ValueError("Inconsistent histogram counts")
            if name == "ttft_ms" and row["passed"] is not passes(row, bins):
                raise ValueError("Inconsistent threshold result")
            totals[name].update(bins)
        drops = sum(
            row["errors"].get(k, 0) for k in ("client_capacity", "scheduler_lag")
        )
        if (
            row["success"] + sum(row["errors"].values()) != row["scheduled"]
            or row["scheduled"] != row["seconds"] * row["target_rps"]
            or row["dropped"] != drops
            or row["attempted"] + drops != row["scheduled"]
            or row["elapsed_seconds"] < row["seconds"]
        ):
            raise ValueError("Inconsistent request counts")
        errors.update(row["errors"])

    earliest = min(r["started_unix"] for r in rows)
    latest = max(r["started_unix"] for r in rows)
    end = max(r["started_unix"] + r["elapsed_seconds"] for r in rows)
    output = summarize(
        {
            **{k: reference[k] for k in fields},
            "generators": len(rows),
            "start_skew_ms": round((latest - earliest) * 1000, 2),
            "started_unix": earliest,
            "elapsed_seconds": end - earliest,
            "target_rps": sum(r["target_rps"] for r in rows),
            "scheduled": sum(r["scheduled"] for r in rows),
            "peak_outstanding_upper_bound": sum(r["peak_outstanding"] for r in rows),
            "scheduler_max_lag_ms": max(r["scheduler_max_lag_ms"] for r in rows),
            "errors": errors,
        },
        totals,
    )
    # A slow generator must not be hidden by a much larger, faster one.
    output["passed"] &= all(r["passed"] for r in rows)
    return output


def merge(paths):
    with ExitStack() as stack:
        files = [stack.enter_context(path.open(encoding="utf-8")) for path in paths]
        manifest = None
        passed = True
        count = 0
        for count, lines_in_phase in enumerate(zip_longest(*files), 1):
            if None in lines_in_phase:
                raise ValueError("Different numbers of phases")
            rows = [json.loads(line) for line in lines_in_phase]
            identity = [
                (r["run_id"], r["generator_id"], r["model"], r["phase_count"])
                for r in rows
            ]
            if manifest is None:
                manifest = identity
            if identity != manifest or any(r["phase"] != count for r in rows):
                raise ValueError("Inconsistent run or unexpected phase order")
            summary = merge_phase(rows)
            print(json.dumps(summary), flush=True)
            passed &= summary["passed"]
        if not manifest or count != manifest[0][3]:
            raise ValueError("Empty or incomplete report")
        return 0 if passed else 1


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--port", type=int, default=8000)
    target.add_argument(
        "--simulator-url", help="HTTPS origin or HTTPS inference base ending in /inf"
    )
    target.add_argument(
        "--merge", type=Path, nargs="+", help="merge saved reports offline"
    )
    parser.add_argument(
        "--authorize-remote-simulator",
        action="store_true",
        help="confirm authorization to test this dedicated echo simulator",
    )
    parser.add_argument(
        "--ca-file", type=Path, help="trusted CA bundle for the HTTPS simulator"
    )
    parser.add_argument("--model", default="lab-model")
    parser.add_argument("--concurrency", type=int, default=256)
    parser.add_argument("--phases", default="20x30,40x10,20x10")
    parser.add_argument("--p99-ms", type=int, help="fail any phase exceeding this TTFT")
    parser.add_argument(
        "--report", type=Path, help="write histograms to a new JSONL file"
    )
    parser.add_argument(
        "--run-id", help="shared measurement ID, required with --report"
    )
    parser.add_argument(
        "--generator-id", help="unique within this run, generated if omitted"
    )
    args = parser.parse_args(argv)
    if args.merge:
        if (
            args.report
            or args.authorize_remote_simulator
            or args.ca_file
            or args.p99_ms
        ):
            parser.error("--merge uses only report files and their saved thresholds")
        return args
    if args.report and not args.run_id:
        parser.error("--report requires --run-id")
    if not 1 <= args.port <= 65535 or args.concurrency < 1:
        parser.error("invalid port or concurrency")
    if args.p99_ms is not None and args.p99_ms <= 0:
        parser.error("--p99-ms must be positive")
    try:
        phases = []
        for spec in args.phases.split(","):
            rate, seconds = map(int, spec.split("x"))
            if min(rate, seconds) <= 0 or rate * seconds >= 2**53:
                raise ValueError
            phases.append((rate, seconds))
        args.phases = phases
    except ValueError:
        parser.error(
            "use positive integer rates x seconds below 2^53 slots, e.g. 10x5,15x3"
        )
    if args.simulator_url is not None:
        if not args.authorize_remote_simulator:
            parser.error("--simulator-url requires --authorize-remote-simulator")
        try:
            url = urlsplit(args.simulator_url)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.port == 0
                or url.username is not None
                or url.path not in ("", "/", "/inf", "/inf/")
                or any(c.isspace() or c in "\\?#" for c in args.simulator_url)
            ):
                raise ValueError
        except ValueError:
            parser.error(
                "use a verified HTTPS origin or /inf base without credentials, query or fragment"
            )
        args.base_url = args.simulator_url.rstrip("/")
    else:
        if args.authorize_remote_simulator or args.ca_file:
            parser.error("remote options require --simulator-url")
        args.base_url = f"http://127.0.0.1:{args.port}/inf"
    return args


async def main(argv=None):
    args = parse_args(argv)
    if args.merge:
        try:
            return merge(args.merge)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ArithmeticError,
        ):
            raise SystemExit(
                "Invalid or incomplete load reports. Check run and generator IDs."
            ) from None
    key = os.environ.get("INFERIA_API_KEY", "").strip()
    if not key:
        raise SystemExit("Set INFERIA_API_KEY to a scoped simulator key")
    generator = args.generator_id or secrets.token_hex(8)
    with ExitStack() as stack:
        report = None
        if args.report:
            try:
                report = stack.enter_context(args.report.open("x", encoding="utf-8"))
            except OSError:
                raise SystemExit("Provide a new, writable report path") from None
        async with httpx.AsyncClient(
            base_url=args.base_url,
            headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
            limits=httpx.Limits(
                max_connections=args.concurrency,
                max_keepalive_connections=min(args.concurrency, 100),
            ),
            verify=ssl.create_default_context(cafile=args.ca_file)
            if args.ca_file
            else True,
            trust_env=False,
            follow_redirects=False,
            timeout=12,
        ) as client:
            if args.simulator_url:
                _, error = await attempt(
                    client, args.model, "Inferia echo preflight " + secrets.token_hex(8)
                )
                if error:
                    print(f"Simulator echo preflight failed ({error})", file=sys.stderr)
                    return 1
            passed = True
            for index, (rate, duration) in enumerate(args.phases, 1):
                result, histograms = await phase(client, args, rate, duration)
                print(json.dumps(result), flush=True)
                if report:
                    record = {
                        **result,
                        "run_id": args.run_id,
                        "generator_id": generator,
                        "model": args.model,
                        "phase": index,
                        "phase_count": len(args.phases),
                        "histograms_us": histograms,
                    }
                    print(json.dumps(record), file=report, flush=True)
                passed &= result["passed"]
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
