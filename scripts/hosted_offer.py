#!/usr/bin/env python3
"""Prepare one hosted chat offer offline. Prices are USD per million tokens."""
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
    add("--deployment", required=True, help="exact model ID used in a verified chat request")
    add("--name", required=True, help="customer-facing name")
    add("--key-env", required=True, help="variable name beginning INFERIA_SERVING_ (never the key)")
    add("--context", type=int, required=True, help="total tokens available for input and output")
    add("--max-output", type=int, required=True, help="tokens reserved for the reply")
    add("--input-usd", type=rate, required=True, metavar="USD")
    add("--output-usd", type=rate, required=True, metavar="USD")
    add("--country", required=True, help="two-letter country code, uppercase")
    add("--region", required=True, help="serving location shown to customers")
    add("--channel", required=True, choices=("public", "distributor", "both"))
    add("--output", type=Path, help="create a new file instead of printing YAML")
    args = parser.parse_args(argv)

    try:
        from inferia_hosted.offer import Offer
    except ModuleNotFoundError as exc:
        if exc.name not in {"inferia_hosted", "inferia_hosted.offer"}:
            raise
        parser.error("install the hosted plugin from this checkout with python -m pip install ./plugins/hosted")

    if not 1 <= args.max_output < args.context:
        parser.error("reserve at least one token each for the prompt and reply")
    if any(not text.strip() or not text.isprintable() for text in (args.name, args.region)):
        parser.error("name and region must be nonempty single-line text")

    try:
        offer = Offer(
            id=args.deployment, name=args.name.strip(), service_key_env=args.key_env,
            max_input_tokens=args.context, max_output_tokens=args.max_output, shared_context=True,
            input_micros_per_million=args.input_usd, output_micros_per_million=args.output_usd,
            country_code=args.country, region=args.region.strip(),
            public=args.channel in {"public", "both"},
            distributor=args.channel in {"distributor", "both"},
        )
    except ValidationError as exc:
        options = {
            "id": "deployment", "service_key_env": "key-env",
            "max_input_tokens": "context", "max_output_tokens": "max-output",
            "input_micros_per_million": "input-usd", "output_micros_per_million": "output-usd",
            "country_code": "country",
        }
        issue = exc.errors(include_input=False, include_url=False)[0]
        field = issue["loc"][0]
        parser.error(f"--{options.get(field, field)} {issue['msg']}")

    catalog = yaml.safe_dump([offer.model_dump()], allow_unicode=True, sort_keys=False)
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
