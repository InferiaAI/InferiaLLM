"""Exercise the operator quality check without contacting a real deployment."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from scripts.benchmarks import quality


@pytest.fixture
def flags(tmp_path, monkeypatch):
    monkeypatch.setenv("INFERIA_API_KEY", "new-key")
    monkeypatch.setenv("INFERIA_BASELINE_KEY", "old-key")
    path = tmp_path / "cases.jsonl"
    path.write_text(
        '{"prompt":"private input","text":"private answer"}\n'
        '{"prompt":"format","json":{"value":1,"checks":[true,null]}}\n'
    )
    return [
        "--authorize-test",
        "--origin",
        "https://site.test",
        "--candidate",
        "new",
        "--cases",
        str(path),
    ]


def completion(text, model="new", finish="stop"):
    return httpx.Response(
        200,
        headers={"set-cookie": "session=private"},
        json={
            "model": model,
            "choices": [
                {
                    "finish_reason": finish,
                    "message": {"role": "assistant", "content": text},
                }
            ],
        },
    )


def run(flags, handler):
    return asyncio.run(
        quality.check(quality.parse_args(flags), transport=httpx.MockTransport(handler))
    )


def test_paired_regression_even_when_the_average_is_unchanged(flags):
    requests = []

    def handler(request):
        assert request.url == "https://site.test/inf/v1/chat/completions"
        assert request.method == "POST" and "cookie" not in request.headers
        body = json.loads(request.content)
        name = body["model"]
        assert request.headers["authorization"] == f"Bearer {name}-key"
        assert (
            body["temperature"] == 0
            and not body["stream"]
            and body["max_tokens"] == 128
        )
        prompt = body["messages"][0]["content"]
        requests.append((name, prompt))
        if prompt == "format":
            answer = (
                '{"checks":[true,null], "value":1.00}' if name == "new" else "not JSON"
            )
        else:
            answer = "private answer" if name == "old" else "other output"
        return completion(answer, name)

    report = run(flags + ["--baseline", "old", "--min-quality", "0.5"], handler)
    assert requests == [
        (name, prompt)
        for prompt in ("private input", "format")
        for name in ("new", "old")
    ]
    assert report["candidate"] == {"quality_score": 0.5, "failed_lines": [1]}
    assert report["baseline"] == {"quality_score": 0.5, "failed_lines": [2]}
    assert report["regressions"] == [1] and not report["passed"]
    assert "private" not in str(report) and "other output" not in str(report)


def test_matching_baseline_does_not_waive_target(flags):
    def handler(request):
        return completion("private answer", json.loads(request.content)["model"])

    report = run(flags + ["--baseline", "old"], handler)
    assert report["regressions"] == []
    assert report["candidate"] == report["baseline"]
    assert report["candidate"]["quality_score"] == 0.5
    assert not report["passed"]


def test_object_mode_is_explicit_paired_and_never_sends_the_answer(flags):
    path = Path(flags[-1])
    cases = list(map(json.loads, path.read_text().splitlines()))
    path.write_text("\n".join(map(json.dumps, cases)))
    unassisted = run(flags, lambda _: completion("test"))
    cases[1]["response_format"] = {"type": "json_object"}
    path.write_text("\n".join(map(json.dumps, cases)))
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body["messages"][0]["content"] == "private input":
            assert "response_format" not in body
            return completion("private answer", body["model"])
        assert body["response_format"] == {"type": "json_object"}
        assert "checks" not in str(body)
        return completion('{"value":2,"checks":[true,null]}', body["model"])

    report = run(flags + ["--baseline", "old"], handler)
    assert len(requests) == 4
    assert report["quality_suite"] != unassisted["quality_suite"]
    assert (
        report["baseline"]
        == report["candidate"]
        == {"quality_score": 0.5, "failed_lines": [2]}
    )
    assert not report["passed"]


@pytest.mark.parametrize(
    "answer",
    [
        '{"value":true,"checks":[true,null]}',
        '{"value":1,"checks":[1,null]}',
        '{"value":1,"checks":[null,true]}',
        '{"value":1,"value":1,"checks":[true,null]}',
        '{"value":1.00000000000000001,"checks":[true,null]}',
        '{"value":1,"checks":[true,null],"extra":1}',
        '{"value":NaN,"checks":[true,null]}',
        ' ```json\n{"value":1,"checks":[true,null]}\n``` ',
    ],
)
def test_structured_output_is_strict(flags, answer):
    answers = iter(["  private answer\n", answer])
    report = run(flags, lambda _: completion(next(answers)))
    assert report["candidate"]["failed_lines"] == [2]
    assert not report["passed"]


def test_suite_identity_includes_settings_and_expected_answers(flags):
    def score(extra=()):
        return run([*flags, *extra], lambda _: completion("private answer"))

    first = score(["--min-quality", "0.5"])
    assert first["passed"] and not score()["passed"]
    assert first["quality_suite"] == score()["quality_suite"]
    assert first["quality_suite"] != score(["--max-tokens", "64"])["quality_suite"]
    Path(flags[-1]).write_text('{"prompt":"private input","text":"different"}')
    assert first["quality_suite"] != score()["quality_suite"]


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "[]",
        '{"prompt":"private input","text":"same prompt"}',
        '{"prompt":"bad","text":"A","json":{}}',
        '{"prompt":"bad","json":false}',
        '{"prompt":"bad","json":{"x":2,"x":1}}',
        '{"prompt":"bad","text":"  "}',
        '{"prompt":"bad","text":"hi","extra":"value"}',
        '{"prompt":"bad","text":NaN}',
        '{"prompt":"bad","text":"a","response_format":{"type":"json_object"}}',
        '{"prompt":"bad","json":[],"response_format":{"type":"json_object"}}',
        '{"prompt":"bad","json":{},"response_format":{"type":"json_schema"}}',
        '{"prompt":"bad","json":{},"response_format":{"type":"json_object","other":"x"}}',
        '{"prompt":"bad","json":{},"response_format":null}',
    ],
)
def test_entire_suite_validated_before_first_request(flags, invalid):
    path = Path(flags[-1])
    path.write_text(path.read_text() + invalid + "\n")
    with pytest.raises(quality.SiteError, match="line 3"):
        run(flags, lambda _: pytest.fail("unexpected request"))


def test_permissions_and_input_limits(flags, monkeypatch):
    def unexpected(_):
        pytest.fail("unexpected request")

    for options in [
        flags[1:],
        flags + ["--max-tokens", "2049"],
        flags + ["--min-quality", "nan"],
    ]:
        with pytest.raises(SystemExit):
            run(options, unexpected)
    with pytest.raises(quality.SiteError, match="private HTTPS"):
        run(flags + ["--origin", "http://site.test"], unexpected)
    with pytest.raises(quality.SiteError, match="different"):
        run(flags + ["--baseline", "new"], unexpected)
    monkeypatch.setenv("INFERIA_BASELINE_KEY", "new-key")
    with pytest.raises(quality.SiteError, match="separate"):
        run(flags + ["--baseline", "old"], unexpected)
    monkeypatch.delenv("INFERIA_BASELINE_KEY")
    with pytest.raises(quality.SiteError, match="INFERIA_BASELINE_KEY"):
        run(flags + ["--baseline", "old"], unexpected)
    for data in (
        b"",
        b"x" * (8 * 1024 * 1024 + 1),
        b"".join(
            json.dumps({"prompt": str(i), "text": "ok"}).encode() + b"\n"
            for i in range(1001)
        ),
    ):
        Path(flags[-1]).write_bytes(data)
        with pytest.raises(quality.SiteError, match="1000"):
            run(flags, unexpected)


@pytest.mark.parametrize(
    "response",
    [
        completion("private", finish="length"),
        completion("private", model="other"),
        completion(" "),
        httpx.Response(200, text="private"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, text="x" * 131073),
        httpx.Response(200, json={"error": "private"}),
        httpx.Response(307, headers={"location": "https://different.test"}),
        httpx.Response(401, text="private"),
        httpx.Response(503, text="private"),
    ],
)
def test_invalid_exchanges_abort_without_a_score_or_retry(flags, response):
    sent = []

    def handler(request):
        sent.append(request)
        return response

    with pytest.raises(quality.SiteError, match="candidate line 1") as error:
        run(flags, handler)
    assert len(sent) == 1 and "private" not in str(error.value)


def test_request_deadline(flags):
    async def stall(_):
        await asyncio.Event().wait()

    with pytest.raises(quality.SiteError, match="timed out"):
        run(flags + ["--timeout", "0.01"], stall)


def test_cli_exit_codes_and_redaction(flags, monkeypatch, capsys):
    client = httpx.AsyncClient
    answers = iter(
        ["private answer", '{"value":1,"checks":[true,null]}', "wrong", "wrong"]
    )

    def configured(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        assert kwargs["verify"] is True
        kwargs["transport"] = httpx.MockTransport(lambda _: completion(next(answers)))
        return client(**kwargs)

    monkeypatch.setattr(quality.httpx, "AsyncClient", configured)
    assert quality.main(flags) == 0
    assert quality.main(flags) == 1
    monkeypatch.delenv("INFERIA_API_KEY")
    assert quality.main(flags) == 2
    output = capsys.readouterr()
    assert [json.loads(line)["passed"] for line in output.out.splitlines()] == [
        True,
        False,
        False,
    ]
    assert not any(
        secret in output.out + output.err for secret in ("new-key", "private", "wrong")
    )
