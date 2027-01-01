"""Check exact answers on private chat deployments before moving traffic."""

import argparse
import asyncio
from decimal import Decimal, InvalidOperation
import hashlib
from io import BytesIO
import json
from pathlib import Path
import ssl

import httpx

from scripts.benchmarks.compare import unique_fields
from scripts.smoke.inference_load import StreamError, lines
from scripts.smoke.site import CHAT, SiteError, _origin
from scripts.smoke.site_load import credential


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--authorize-test",
        required=True,
        action="store_true",
        help="confirm permission to send these requests",
    )
    parser.add_argument(
        "--origin", required=True, help="private HTTPS origin or HTTP loopback"
    )
    parser.add_argument("--candidate", required=True, help="deployment under review")
    parser.add_argument(
        "--baseline", help="existing deployment to check for regressions"
    )
    parser.add_argument("--cases", required=True, type=Path, help="reviewed JSONL file")
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument(
        "--min-quality", type=float, default=1.0, help="required fraction correct"
    )
    parser.add_argument("--timeout", type=float, default=60, help="seconds per request")
    parser.add_argument("--ca-file", type=Path, help="private CA bundle")
    args = parser.parse_args(argv)
    if not (
        1 <= args.max_tokens <= 2048
        and 0 < args.timeout <= 600
        and 0 < args.min_quality <= 1
    ):
        parser.error(
            "Use 1–2048 tokens, up to 600 seconds and a quality fraction above 0 through 1"
        )
    return args


def reject_constant(_):
    raise ValueError


def parse_json(value):
    return json.loads(
        value,
        object_pairs_hook=unique_fields,
        parse_constant=reject_constant,
        parse_float=Decimal,
        parse_int=Decimal,
    )


def read_cases(path, max_tokens):
    with path.open("rb") as source:
        data = source.read(8 * 1024 * 1024 + 1)
    if not data or len(data) > 8 * 1024 * 1024:
        raise SiteError("Provide 1–1000 cases in a file up to 8 MiB")
    cases = []
    seen = set()
    for line, raw in enumerate(BytesIO(data), 1):
        if line > 1000:
            raise SiteError("Provide at most 1000 cases")
        try:
            item = parse_json(raw.decode("utf-8"))
            prompt = item["prompt"]
            if not isinstance(prompt, str) or not prompt.strip() or prompt in seen:
                raise ValueError
            prompt.encode("utf-8")
            if set(item) == {"prompt", "text"}:
                if not isinstance(item["text"], str) or not item["text"].strip():
                    raise ValueError
            else:
                if set(item) - {"prompt", "json", "response_format"} or not isinstance(
                    item["json"], (dict, list)
                ):
                    raise ValueError
                if "response_format" in item and (
                    item["response_format"] != {"type": "json_object"}
                    or not isinstance(item["json"], dict)
                ):
                    raise ValueError
        except (ValueError, TypeError, KeyError, RecursionError, InvalidOperation):
            raise SiteError(f"Invalid or duplicate case on line {line}") from None
        seen.add(prompt)
        cases.append(item)
    # Changing the scorer or generation settings must invalidate a comparison.
    digest = hashlib.sha256(f"exact-v1/{max_tokens}/".encode() + data).hexdigest()
    return cases, digest


def same_value(left, right):
    # Python would otherwise accept JSON true as 1, even inside a nested object.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            same_value(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same_value(a, b) for a, b in zip(left, right)
        )
    return left == right


def matches(case, answer):
    if "text" in case:
        return answer.strip() == case["text"].strip()
    try:
        return same_value(case["json"], parse_json(answer))
    except (ValueError, InvalidOperation, RecursionError):
        return False


async def reply(client, model, headers, case, args):
    client.cookies.clear()
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": args.max_tokens,
        "stream": False,
        "messages": [{"role": "user", "content": case["prompt"]}],
    }
    if "response_format" in case:
        payload["response_format"] = case["response_format"]
    async with (
        asyncio.timeout(args.timeout),
        client.stream("POST", CHAT, headers=headers, json=payload) as response,
    ):
        if response.status_code != 200:
            raise SiteError(f"HTTP {response.status_code}")
        body = parse_json(
            b"\n".join([line async for line in lines(response)]).decode("utf-8")
        )
    (choice,) = body["choices"]
    message = choice["message"]
    answer = message["content"]
    if (
        "error" in body
        or body.get("model") != model
        or choice.get("finish_reason") != "stop"
        or message.get("role") != "assistant"
        or message.get("tool_calls")
        or not isinstance(answer, str)
        or not answer.strip()
    ):
        raise SiteError("Incomplete or unexpected chat reply")
    return answer


async def check(args, *, transport=None):
    origin = _origin(args.origin)
    targets = {"candidate": (args.candidate, credential("INFERIA_API_KEY"))}
    if args.baseline is not None:
        headers = credential("INFERIA_BASELINE_KEY")
        if args.candidate == args.baseline or headers == targets["candidate"][1]:
            raise SiteError("Use different deployment names and separate scoped keys")
        targets["baseline"] = (args.baseline, headers)
    if any(not name or name != name.strip() for name, _ in targets.values()):
        raise SiteError("Provide a deployment name without surrounding whitespace")
    cases, digest = read_cases(args.cases, args.max_tokens)
    missed = {role: [] for role in targets}
    verify = ssl.create_default_context(cafile=args.ca_file) if args.ca_file else True
    async with httpx.AsyncClient(
        base_url=origin,
        trust_env=False,
        follow_redirects=False,
        transport=transport,
        verify=verify,
        timeout=args.timeout,
        headers={"Accept-Encoding": "identity"},
    ) as client:
        for line, case in enumerate(cases, 1):
            for role, (name, headers) in targets.items():
                try:
                    answer = await reply(client, name, headers, case, args)
                except SiteError as exc:
                    raise SiteError(f"{role} line {line}: {exc}") from None
                except (TimeoutError, httpx.TimeoutException):
                    raise SiteError(f"{role} line {line}: request timed out") from None
                except (
                    httpx.HTTPError,
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    StreamError,
                    RecursionError,
                    InvalidOperation,
                ):
                    raise SiteError(
                        f"{role} line {line}: connection or reply error"
                    ) from None
                if not matches(case, answer):
                    missed[role].append(line)
    report = {
        "quality_suite": digest,
        "cases": len(cases),
        "min_quality": args.min_quality,
        "max_tokens": args.max_tokens,
    }
    for role, failures in missed.items():
        score = (len(cases) - len(failures)) / len(cases)
        report[role] = {"quality_score": score, "failed_lines": failures}
    if "baseline" in missed:
        report["regressions"] = sorted(
            set(missed["candidate"]) - set(missed["baseline"])
        )
    meets_target = report["candidate"]["quality_score"] >= args.min_quality
    report["passed"] = meets_target and not report.get("regressions")
    return report


def main(argv=None):
    args = parse_args(argv)
    try:
        report = asyncio.run(check(args))
    except SiteError as exc:
        print(json.dumps({"passed": False, "error": str(exc)}))
        return 2
    except (OSError, ValueError, httpx.InvalidURL):
        print(
            json.dumps(
                {
                    "passed": False,
                    "error": "Check case file, private origin and TLS settings",
                }
            )
        )
        return 2
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
