"""Check one private InferiaLLM origin and one deployed chat model."""

import argparse
import asyncio
import ipaddress
import json
import os
import secrets
import ssl
import time
from urllib.parse import urlsplit

import httpx

if __package__:
    from .inference_load import StreamError, lines
else:
    from inference_load import StreamError, lines


CHAT = "/inf/v1/chat/completions"


class SiteError(Exception):
    """A diagnostic safe to print without response bodies or credentials."""


def _origin(value):
    try:
        url = urlsplit(value)
        host = url.hostname
        if (
            not host
            or url.scheme not in {"http", "https"}
            or url.path not in ("", "/")
            or url.port == 0
            or url.netloc.endswith(":")
            or not value.isascii()
            or not value.isprintable()
            or any(c in value for c in " \\@%?#")
        ):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if host.replace(".", "").isdigit():
                raise ValueError
            loopback = host == "localhost"
        else:
            if not address.is_private or address.is_unspecified or address.is_multicast:
                raise ValueError
            loopback = address.is_loopback
        if url.scheme == "http" and not loopback:
            raise ValueError
        return value.rstrip("/")
    except ValueError:
        raise SiteError(
            "Use a private HTTPS origin or HTTP loopback without a path or credentials"
        ) from None


def _ms(start):
    return round((time.monotonic() - start) * 1000, 2)


async def _stream(response, start):
    first, done, text = None, False, []
    async for line in lines(response):
        if not line.startswith(b"data:"):
            continue
        if done:
            raise SiteError("Stream sent data after [DONE]")
        data = line[5:].strip()
        if data == b"[DONE]":
            done = True
            continue
        event = json.loads(data)
        if "error" in event:
            raise SiteError("Stream returned an error event")
        for choice in event["choices"]:
            token = choice["delta"].get("content")
            if token:
                if first is None:
                    first = _ms(start)
                text.append(token)
    if not done:
        raise SiteError("Stream ended without [DONE]")
    return "".join(text), first


async def _check_reply(response, stage, start, message, report):
    if stage == "stream":
        content, report["ttft_ms"] = await _stream(response, start)
    else:
        body = b"\n".join([line async for line in lines(response)])
        reply = json.loads(body)
        if "error" in reply:
            raise SiteError("Chat returned an error")
        content = reply["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise SiteError(f"{stage} returned no text")
    if report["echo"] and content.strip() != message:
        raise SiteError(f"{stage} echo mismatch")


async def check_site(
    origin, model, key, *, echo=False, timeout=60, ca_file=None, transport=None
):
    """Run once. Return timings or raise SiteError. The deadline covers all requests."""
    origin = _origin(origin)
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise SiteError("Set INFERIA_API_KEY to a deployment-scoped key")
    if not model.strip() or not 0 < timeout <= 600:
        raise SiteError(
            "Provide a deployment name and a timeout above zero and at most 600 seconds"
        )
    report = {"echo": echo}
    stage = "TLS setup"
    try:
        verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                base_url=origin,
                trust_env=False,
                follow_redirects=False,
                verify=verify,
                headers={"Accept-Encoding": "identity"},
                transport=transport,
                timeout=httpx.Timeout(timeout, connect=min(10, timeout)),
            ) as client,
        ):
            for stage in ("livez", "servingz", "readyz", "anonymous", "chat", "stream"):
                client.cookies.clear()
                kwargs = {}
                method, path = "GET", "/" + stage
                if stage in {"anonymous", "chat", "stream"}:
                    method, path = "POST", CHAT
                    message = (
                        "site " + secrets.token_hex(8)
                        if echo
                        else "Reply with the word ready."
                    )
                    kwargs["json"] = {
                        "model": model,
                        "messages": [{"role": "user", "content": message}],
                        "stream": stage == "stream",
                        "max_tokens": 64,
                    }
                    if stage != "anonymous":
                        kwargs["headers"] = {"Authorization": "Bearer " + key}
                start = time.monotonic()
                async with client.stream(method, path, **kwargs) as response:
                    expected = (401, 403) if stage == "anonymous" else (200,)
                    if response.status_code not in expected:
                        raise SiteError(
                            f"{stage} returned unexpected HTTP {response.status_code}"
                        )
                    if stage == "anonymous":
                        report["anonymous_status"] = response.status_code
                    elif stage in {"chat", "stream"}:
                        await _check_reply(response, stage, start, message, report)
                    elif response.headers.get("content-type", "").startswith(
                        "text/html"
                    ):
                        raise SiteError(f"{stage} returned a web page")
                report[stage + "_ms"] = _ms(start)
    except (TimeoutError, httpx.TimeoutException):
        raise SiteError(f"{stage} timed out") from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        raise SiteError(f"{stage} connection or TLS failure") from None
    except (
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        TypeError,
        StreamError,
        RecursionError,
    ):
        raise SiteError(f"{stage} invalid or oversized response") from None
    return {"passed": True, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--origin", required=True, help="Private HTTPS origin or HTTP loopback"
    )
    parser.add_argument("--model", required=True, help="Inferia deployment name")
    parser.add_argument(
        "--echo", action="store_true", help="Require exact simulator echoes"
    )
    parser.add_argument(
        "--timeout", type=float, default=60, help="Total seconds, default 60"
    )
    parser.add_argument("--ca-file", help="Private CA certificate bundle")
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(check_site(key=os.getenv("INFERIA_API_KEY"), **vars(args)))
    except SiteError as exc:
        report = {"passed": False, "error": str(exc)}
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
