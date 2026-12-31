"""Private site acceptance checks use mock HTTP exchanges only."""

import asyncio
import json

import httpx
import pytest

from scripts.smoke import site


ORIGIN = "https://inference.example.test"
KEY = "scoped-secret"


def respond(request, *, denied=401, echo=True):
    if request.method == "GET":
        assert "authorization" not in request.headers
        return httpx.Response(200, headers={"set-cookie": "session=ignored"})
    assert request.url.path == site.CHAT
    assert "cookie" not in request.headers
    if "authorization" not in request.headers:
        return httpx.Response(denied)
    assert request.headers["authorization"] == "Bearer " + KEY
    body = json.loads(request.content)
    message = body["messages"][0]["content"] if echo else "normal output"
    if not body["stream"]:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": message}}]}
        )
    events = [
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": message[:2]}}]},
        {"choices": [{"delta": {"content": message[2:]}}]},
        {"choices": [], "usage": {}},
    ]
    data = "".join("data: " + json.dumps(event) + "\r\n\r\n" for event in events)
    return httpx.Response(200, text=data + "data: [DONE]\n\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("echo,denied", [(False, 401), (True, 403)])
async def test_site_checks_in_order_and_redacts_results(echo, denied):
    requests = []

    def handler(request):
        requests.append(request)
        return respond(request, denied=denied, echo=echo)

    report = await site.check_site(
        ORIGIN, "model", KEY, echo=echo, transport=httpx.MockTransport(handler)
    )
    assert report["passed"] and report["anonymous_status"] == denied
    assert [r.url.path for r in requests] == [
        "/livez",
        "/servingz",
        "/readyz",
        *([site.CHAT] * 3),
    ]
    assert 0 <= report["ttft_ms"] <= report["stream_ms"] and report["chat_ms"] >= 0
    assert KEY not in str(report)
    for request in requests[-2:]:
        assert json.loads(request.content)["messages"][0]["content"] not in str(report)


@pytest.mark.parametrize(
    "bad",
    [
        "http://inference.example.test",
        "http://10.0.0.2",
        "https://8.8.8.8",
        "https://user:secret@inference.test",
        "https://inference.test:0",
        "https://inference.test:65536",
        "https://inference.test/inf",
        "https://inference.test?key=secret",
        "http://127.0.0.1#secret",
        "https://inference.test\\@other.test",
        "https://%40example.test",
        "ftp://localhost",
        "http://[::",
        "http://localhost\n",
    ],
)
def test_unsafe_origin_is_rejected_without_printing_it(bad):
    with pytest.raises(site.SiteError) as error:
        site._origin(bad)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "origin",
    [
        ORIGIN,
        "https://10.0.0.5:8443",
        "http://127.0.0.1:8000",
        "http://[::1]",
        "http://localhost",
    ],
)
def test_origin_without_base_path(origin):
    assert site._origin(origin + "/") == origin


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,status", [("/readyz", 503), ("/servingz", 302), (site.CHAT, 200)]
)
async def test_probe_stops_before_sending_key_on_failed_health_or_access_check(
    path, status
):
    def handler(request):
        assert "authorization" not in request.headers
        if request.url.path == path:
            return httpx.Response(
                status, text=KEY, headers={"location": "https://other.test/"}
            )
        return respond(request)

    with pytest.raises(site.SiteError, match=f"HTTP {status}") as error:
        await site.check_site(
            ORIGIN, "model", KEY, transport=httpx.MockTransport(handler)
        )
    assert KEY not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        'data: {"choices":[{"delta":{"content":"incomplete"}}]}\n\n',
        'data: {"error":"private"}\n\ndata: [DONE]\n\n',
        'data: {"choices":[{"delta":{"content":""}}]}\n\ndata: [DONE]\n\n',
        'data: [DONE]\n\ndata: {"choices":[]}\n\n',
        "data: invalid json",
        "x" * 131073,
    ],
    ids=["missing-done", "engine-error", "blank", "after-done", "invalid", "too-large"],
)
async def test_stream_must_deliver_content_and_terminate_cleanly(body):
    def handler(request):
        if request.content and json.loads(request.content)["stream"]:
            return httpx.Response(200, text=body)
        return respond(request)

    with pytest.raises(site.SiteError) as error:
        await site.check_site(
            ORIGIN, "model", KEY, transport=httpx.MockTransport(handler)
        )
    assert "private" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["livez", "chat"])
async def test_web_fallback_and_blank_chat_fail(stage):
    def handler(request):
        if stage == "livez":
            return httpx.Response(200, headers={"content-type": "text/html"})
        if "authorization" in request.headers:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": " "}}]}
            )
        return respond(request)

    with pytest.raises(site.SiteError, match=stage):
        await site.check_site(
            ORIGIN, "model", KEY, transport=httpx.MockTransport(handler)
        )


@pytest.mark.asyncio
async def test_echo_and_total_timeout():
    async def stall(_):
        await asyncio.Event().wait()

    with pytest.raises(site.SiteError, match="timed out"):
        await site.check_site(
            ORIGIN, "model", KEY, timeout=0.01, transport=httpx.MockTransport(stall)
        )
    with pytest.raises(site.SiteError, match="echo mismatch"):
        await site.check_site(
            ORIGIN,
            "model",
            KEY,
            echo=True,
            transport=httpx.MockTransport(lambda request: respond(request, echo=False)),
        )


def test_cli_reads_key_only_from_environment_and_never_prints_it(monkeypatch, capsys):
    args = ["--origin", ORIGIN, "--model", "model", "--echo"]
    monkeypatch.delenv("INFERIA_API_KEY", raising=False)
    assert site.main(args) == 1
    assert json.loads(capsys.readouterr().out)["passed"] is False
    monkeypatch.setenv("INFERIA_API_KEY", KEY)
    client = httpx.AsyncClient

    def checked_client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        assert kwargs["verify"] is True
        kwargs["transport"] = httpx.MockTransport(respond)
        return client(**kwargs)

    monkeypatch.setattr(site.httpx, "AsyncClient", checked_client)
    assert site.main(args) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["passed"] and KEY not in output.out + output.err
