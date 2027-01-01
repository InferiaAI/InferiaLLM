#!/usr/bin/env python3
"""Prepare one hosted offer offline. Set token prices for chat or a fixed price per result."""
import argparse
import os
import re
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import ValidationError


def rate(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,6})?", text):
        raise argparse.ArgumentTypeError("use a nonnegative price with up to six decimal places")
    return int(Decimal(text) * 1_000_000)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add = parser.add_argument
    add("--deployment", required=True, help="exact model ID used in a verified request")
    add("--public-id", help="stable chat model ID used by clients, defaults to --deployment")
    add("--candidate", help="second verified chat deployment")
    add("--candidate-key-env", help="variable holding the candidate deployment's serving key")
    add("--candidate-percent", type=int, help="percentage of accounts to route to the candidate")
    add("--candidate-channel", choices=("public", "distributor", "both"))
    add("--fallback", help="verified chat deployment for requests that could not be dispatched")
    add("--fallback-key-env", help="variable holding the fallback deployment's serving key")
    add("--fallback-channel", choices=("public", "distributor", "both"))
    add("--async-jobs", action="store_true", help="enable resumable jobs on a video service")
    add("--name", required=True, help="customer-facing name")
    add("--key-env", required=True, help="variable name beginning INFERIA_SERVING_ (never the key)")
    add("--task", choices=("chat", "ocr", "rerank", "image", "video", "embedding", "speech", "transcription"), default="chat")
    add("--context", type=int, help="total chat tokens available for input and output")
    add("--max-output", type=int, help="tokens reserved for the reply")
    add("--input-usd", type=rate, metavar="USD", help="USD per million input tokens")
    add("--output-usd", type=rate, metavar="USD", help="USD per million output tokens")
    add("--request-usd", type=rate, metavar="USD", help="USD for one successful non-chat result")
    add("--max-characters", type=int, help="maximum prompt or text length")
    add("--max-page-tokens", type=int, help="maximum text output per OCR page")
    add("--max-documents", type=int, help="maximum number of passages per search")
    add("--seconds", type=int, help="video duration or maximum recording length")
    add("--size", help="image or video dimensions, e.g. 1280x720")
    add("--voice", help="voice supported by the speech deployment")
    add("--country", required=True, help="two-letter country code, uppercase")
    add("--region", required=True, help="serving location shown to customers")
    add("--channel", required=True, choices=("public", "distributor", "both"))
    add("--output", type=Path, help="create a new file instead of printing YAML")
    args = parser.parse_args(argv)

    try:
        from inferia_hosted.offer import Offer, ServiceOffer
    except ModuleNotFoundError as exc:
        if exc.name not in {"inferia_hosted", "inferia_hosted.offer"}:
            raise
        parser.error("install the hosted plugin from this checkout with python -m pip install ./plugins/hosted")

    chat = (args.context, args.max_output, args.input_usd, args.output_usd)
    rollout = (args.candidate, args.candidate_key_env, args.candidate_percent, args.candidate_channel)
    backup = (args.fallback, args.fallback_key_env, args.fallback_channel)
    candidate = fallback = None
    if args.async_jobs and args.task != "video":
        parser.error("use --async-jobs only with video")
    if args.task == "chat":
        if any(value is not None for value in rollout):
            if None in rollout:
                parser.error("set --candidate, --candidate-key-env, --candidate-percent and --candidate-channel together")
            candidate = dict(deployment=args.candidate, service_key_env=args.candidate_key_env,
                             percent=args.candidate_percent, channel=args.candidate_channel)
        if any(value is not None for value in backup):
            if None in backup:
                parser.error("set --fallback, --fallback-key-env and --fallback-channel together")
            fallback = dict(deployment=args.fallback, service_key_env=args.fallback_key_env,
                            channel=args.fallback_channel)
        if None in chat or not 1 <= args.max_output < args.context:
            parser.error("set --context, --max-output below context, --input-usd and --output-usd")
        if any(value is not None for value in
               (args.request_usd, args.max_characters, args.voice, args.size, args.seconds,
                args.max_page_tokens, args.max_documents)):
            parser.error("use only token limits and prices for chat")
    elif args.public_id is not None or any(value is not None for value in rollout + backup):
        parser.error("only chat supports a public alias, candidate or fallback")
    elif args.request_usd is None or any(value is not None for value in chat):
        parser.error("use --request-usd without chat prices or token limits")
    if any(not text.strip() or not text.isprintable() for text in (args.name, args.region)):
        parser.error("name and region must be nonempty single-line text")

    try:
        common = dict(
            id=args.deployment if args.public_id is None else args.public_id,
            name=args.name.strip(), service_key_env=args.key_env,
            country_code=args.country, region=args.region.strip(),
            public=args.channel in {"public", "both"},
            distributor=args.channel in {"distributor", "both"},
        )
        if args.task == "chat":
            offer = Offer(
                **common, max_input_tokens=args.context, max_output_tokens=args.max_output,
                deployment=args.deployment if args.public_id is not None else None,
                candidate=candidate, fallback=fallback,
                shared_context=True, input_micros_per_million=args.input_usd,
                output_micros_per_million=args.output_usd,
            )
        else:
            offer = ServiceOffer(
                **common, task=args.task, request_micros=args.request_usd, voice=args.voice,
                async_jobs=args.async_jobs,
                max_page_tokens=args.max_page_tokens, max_documents=args.max_documents,
                seconds=args.seconds, size=args.size, max_characters=args.max_characters,
            )
    except ValidationError as exc:
        options = {
            "id": "public-id" if args.public_id is not None else "deployment", "service_key_env": "key-env",
            "max_input_tokens": "context", "max_output_tokens": "max-output",
            "input_micros_per_million": "input-usd", "output_micros_per_million": "output-usd",
            "country_code": "country",
            "request_micros": "request-usd", "max_characters": "max-characters",
        }
        issue = exc.errors(include_input=False, include_url=False)[0]
        field = issue["loc"][0] if issue["loc"] else "task"
        parser.error(f"--{options.get(field, field)} {issue['msg']}")

    entry = offer.model_dump(exclude_none=True)
    if not args.async_jobs:
        entry.pop("async_jobs", None)
    catalog = yaml.safe_dump([entry], allow_unicode=True, sort_keys=False)
    if args.output is None:
        print(catalog, end="")
        return
    try:
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(catalog)
    except FileExistsError:
        parser.error("output already exists. Choose a new path for review")
    except OSError as exc:
        parser.error(f"cannot create catalog ({exc.strerror})")


if __name__ == "__main__":
    main()
