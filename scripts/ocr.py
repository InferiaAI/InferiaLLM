"""Render a PDF locally and send selected pages to a private or hosted OCR model."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import httpx

from scripts.smoke.site import SiteError, _origin


def _poppler(program, *args):
    # Keep the application key out of the local PDF tools' environment.
    try:
        return subprocess.run(
            [program, *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            env={"PATH": os.environ["PATH"], "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
        ).stdout
    except FileNotFoundError:
        raise SiteError("Install Poppler's pdfinfo and pdftoppm commands") from None
    except (subprocess.SubprocessError, OSError):
        raise SiteError(
            "Could not read PDF. Check the file, encryption and local page limits."
        ) from None


def pages(path: Path, first: int, last: int | None) -> range:
    if not path.is_file() or path.stat().st_size > 100 << 20:
        raise SiteError("Choose a PDF file up to 100 MiB")
    match = re.search(rb"^Pages:\s+([0-9]+)$", _poppler("pdfinfo", path), re.MULTILINE)
    if not match:
        raise SiteError("Could not determine page count")
    count = int(match[1])
    end = count if last is None else last
    if not 1 <= first <= end <= count or end - first >= 100:
        raise SiteError(f"Choose up to 100 consecutive pages from 1 to {count}")
    return range(first, end + 1)


def render(path, number):
    with TemporaryDirectory() as temp:
        page = str(number)
        _poppler(
            "pdftoppm",
            "-f",
            page,
            "-l",
            page,
            "-singlefile",
            "-scale-to",
            "2048",
            "-png",
            path,
            Path(temp) / "page",
        )
        image = Path(temp) / "page.png"
        if not image.is_file() or image.stat().st_size > (8 << 20) - 4096:
            raise SiteError(f"Page {number} could not fit the upload limit")
        return image.read_bytes()


def extract(client, model, number, image, batch):
    if batch:
        response = client.post(
            "/api/hosted/v1/ocr",
            data={"model": model},
            files={"file": ("page.png", image, "image/png")},
            headers={"Idempotency-Key": f"ocr-{batch}-{number}"},
        )
    else:
        response = client.post(
            "/inf/v1/ocr",
            json={
                "model": model,
                "image": base64.b64encode(image).decode("ascii"),
            },
        )
    if response.status_code != 200:
        raise SiteError(
            f"Page {number} returned HTTP {response.status_code}. Check usage before retrying."
        )
    try:
        result = response.json()
        if not isinstance(result["text"], str) or result["truncated"] is not False:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise SiteError(
            f"Page {number} returned incomplete text. Review the original."
        ) from None
    return {"page": number, "text": result["text"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--origin", required=True, help="HTTPS origin without a path")
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--output", type=Path, required=True, help="new JSON Lines file"
    )
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int)
    parser.add_argument(
        "--hosted-batch", help="use a hosted key and one unique batch ID per document"
    )
    args = parser.parse_args(argv)
    key = os.environ.get("INFERIA_API_KEY", "").strip()
    if not key:
        parser.error("Set INFERIA_API_KEY")
    if args.hosted_batch is not None and not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", args.hosted_batch
    ):
        parser.error("Choose a 1–64 character batch ID using letters, digits, - or _")
    completed = 0
    try:
        origin = _origin(args.origin)
        path = args.pdf.resolve()
        selection = pages(path, args.first, args.last)
        with httpx.Client(
            base_url=origin,
            headers={"Authorization": f"Bearer {key}"},
            trust_env=False,
            follow_redirects=False,
            timeout=150,
        ) as client:
            with os.fdopen(
                os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                "w",
                encoding="utf-8",
            ) as out:
                for number in selection:
                    row = extract(
                        client,
                        args.model,
                        number,
                        render(path, number),
                        args.hosted_batch,
                    )
                    print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                    completed += 1
    except FileExistsError:
        parser.error("Choose a new output file")
    except (OSError, httpx.HTTPError, SiteError) as exc:
        detail = (
            str(exc)
            if isinstance(exc, SiteError)
            else "Check local files and connectivity."
        )
        print(f"Stopped after {completed} pages. {detail}", file=sys.stderr)
        return 1
    print(f"Saved {completed} pages. Verify the extracted text against the original.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
