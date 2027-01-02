"""Exercise llm-d echo replicas through a local Kubernetes port forward.

Use the same hot prefixes across runs to measure reuse. Every suffix is unique
so a replay, truncated stream or reply for a different request fails the test.
"""

import argparse
import asyncio
from collections import Counter
import json
import os
import re
import secrets

import httpx

from . import inference_load as load


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add = parser.add_argument
    add("--url", required=True, help="loopback URL ending in /v1/chat/completions")
    add("--model", default="lab-model")
    add("--rps", type=int, required=True)
    add("--seconds", type=int, required=True)
    add("--max-inflight", dest="concurrency", type=int, default=256)
    add("--timeout", type=float, default=15, help="deadline per stream in seconds")
    add("--p99-ms", type=int, help="first text deadline at the 99th percentile")
    add(
        "--pattern",
        choices=("hot", "cold", "mixed"),
        default="hot",
        help="repeat prefixes, use unique prefixes, or alternate between the two",
    )
    add("--prefixes", type=int, default=4, help="number of hot prefixes in rotation")
    add(
        "--prefix-offset",
        type=int,
        default=0,
        help="seed a disjoint range on one engine",
    )
    add("--prefix-words", type=int, default=64, help="words before the unique suffix")
    args = parser.parse_args(argv)
    match = re.fullmatch(
        r"(https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?(?:/inf)?)"
        r"/v1/chat/completions",
        args.url,
    )
    if not match or not 1 <= int(match[2] or "80") <= 65535:
        parser.error("use a loopback simulator or gateway chat URL")
    args.base_url = match[1]
    if not 1 <= args.rps <= 10000 or not 1 <= args.seconds <= 3600:
        parser.error("choose 1–10000 requests/s for 1–3600 seconds")
    if not 1 <= args.concurrency <= 10000 or not 0 < args.timeout <= 600:
        parser.error("use 1–10000 concurrent requests and a timeout up to 600 seconds")
    if args.p99_ms is not None and not 0 < args.p99_ms <= args.timeout * 1000:
        parser.error("set a positive first text deadline within the stream timeout")
    if not 0 <= args.prefix_offset <= 10000:
        parser.error("choose a prefix offset between 0 and 10000")
    if not 1 <= args.prefixes <= 10000 or not 1 <= args.prefix_words <= 256:
        parser.error("choose 1–10000 hot prefixes of 1–256 words")
    if not args.model.strip():
        parser.error("provide a model name")
    return args


def prompt(args, nonce, index):
    # Keep both workloads the same length. The first token determines reuse.
    # 64 words cover Inferia's default 512-character routing window.
    mixed = args.pattern == "mixed"
    if args.pattern == "cold" or (mixed and index % 2):
        first = f"c{index:08x}{nonce}"
    else:
        group = args.prefix_offset + (index // 2 if mixed else index) % args.prefixes
        first = f"h{group:08x}0000000000000000"
    return first + " capacity" * (args.prefix_words - 1) + f" request {nonce} {index}"


async def run(args, *, transport=None):
    key = os.getenv("INFERIA_API_KEY", "").strip()
    headers = {"Accept-Encoding": "identity"}
    if key:
        if not key.isascii() or not key.isprintable() or " " in key:
            raise SystemExit("Use a valid simulator key or unset INFERIA_API_KEY")
        headers["Authorization"] = f"Bearer {key}"
    nonce = secrets.token_hex(8)
    served = Counter()
    inputs = outputs = cached = 0

    def measure(first, usage):
        nonlocal inputs, outputs, cached
        if not isinstance(usage, dict):
            raise load.StreamError("missing_usage")
        prompt_count = usage.get("prompt_tokens")
        output_count = usage.get("completion_tokens")
        hits = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if (
            any(type(n) is not int for n in (prompt_count, output_count, hits))
            or not 0 <= hits <= prompt_count
            or prompt_count <= 0
            or not 0 < output_count <= args.prefix_words + 4
            or usage.get("total_tokens") != prompt_count + output_count
        ):
            raise load.StreamError("invalid_usage")
        inputs += prompt_count
        outputs += output_count
        cached += hits

    async def stream(index, due):
        first, error = await load.attempt(
            client,
            args.model,
            prompt(args, nonce, index),
            timeout=args.timeout,
            # One token per word with the simulator's built-in tokenizer.
            max_tokens=args.prefix_words + 4,
            verify_echo=True,
            measure=measure,
        )
        if error is None:
            served[index // args.rps] += 1
        return first, error

    async with httpx.AsyncClient(
        base_url=args.base_url,
        headers=headers,
        # Retire idle connections before the gateway's five-second keepalive.
        limits=httpx.Limits(max_connections=args.concurrency, keepalive_expiry=2),
        timeout=args.timeout,
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    ) as client:
        report, _ = await load.phase(
            client, args, args.rps, args.seconds, run_stream=stream
        )
    return {
        **report,
        "pattern": args.pattern,
        "hot_prefixes": args.prefixes if args.pattern != "cold" else 0,
        "prefix_words": args.prefix_words,
        "prompt_tokens": inputs,
        "cached_tokens": cached,
        "cache_hit_pct": round(100 * cached / inputs, 3) if inputs else None,
        "completion_tokens": outputs,
        "output_tokens_per_second": round(outputs / report["elapsed_seconds"], 2),
        # Bucket by scheduled arrival so a long timeout cannot hide an outage.
        "failures_by_second": {
            second: args.rps - served[second]
            for second in range(args.seconds)
            if served[second] < args.rps
        },
    }


def main(argv=None):
    report = asyncio.run(run(parse_args(argv)))
    print(json.dumps(report), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
