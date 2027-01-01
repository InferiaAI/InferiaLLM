"""Private chat load acceptance, including wire and usage evidence."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from scripts.smoke import inference_load as load
from scripts.smoke import site_load as site

DEPLOYMENT = "33af204f-499f-4574-a41f-e9452cc46776"
USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}


@pytest.fixture
def flags(tmp_path, monkeypatch):
    monkeypatch.setenv("INFERIA_API_KEY", "scoped-key")
    monkeypatch.setenv("INFERIA_REPORT_TOKEN", "report-access")
    path = tmp_path / "prompts"
    path.write_text("Synthetic prompt\nSecond prompt\n")
    return [
        "--authorize-load",
        "--origin",
        "https://example.test",
        "--deployment-id",
        DEPLOYMENT,
        "--model",
        "support",
        "--prompts",
        str(path),
        "--max-tokens",
        "32",
        "--rps",
        "10",
        "--seconds",
        "11",
        "--concurrency",
        "4",
        "--p99-ms",
        "30",
        "--p99-latency-ms",
        "60",
        "--p95-tpot-ms",
        "15",
        "--settle-seconds",
        "0",
    ]


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--min-success-pct", "nan"],
        ["--seconds", "8"],
        ["--p99-ms", "1000"],
        ["--min-output-tokens", "1"],
    ],
)
def test_requires_explicit_safe_plan(flags, extra):
    with pytest.raises(SystemExit):
        site.parse_args(flags + extra if extra else flags[1:])


class ScriptedSite:
    now = 0
    reports = 0
    streams = 0
    rejected = 0
    first = 0.01
    tail = 0.02
    stall = 0
    mismatch = None

    async def sleep(self, delay):
        deadline = self.now + delay + self.stall
        await asyncio.sleep(0)
        self.now = max(self.now, deadline)
        self.stall = 0

    def handle(self, request):
        if request.method == "GET":
            assert request.url.path == "/api/management/insights/summary"
            assert request.headers["Authorization"] == "Bearer report-access"
            assert request.url.params["deployment_id"] == DEPLOYMENT
            self.reports += 1
            n = self.streams
            totals = {key: count * n for key, count in USAGE.items()}
            if self.mismatch in totals and n:
                totals[self.mismatch] += 1
            return httpx.Response(
                200,
                json={
                    "totals": dict(
                        totals, requests=n, successful_requests=n, failed_requests=0
                    ),
                    "ttft_ms": {"samples": n},
                    "throughput": {
                        "decode_samples": n
                        - int(bool(n) and self.mismatch == "samples")
                    },
                },
            )
        assert request.url.path == "/inf/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer scoped-key"
        body = json.loads(request.content)
        assert body["stream_options"]["include_usage"]
        if self.rejected:
            self.rejected -= 1
            return httpx.Response(429)
        self.streams += 1
        self.now += self.first
        return httpx.Response(200, stream=self.Response(self))

    class Response(httpx.AsyncByteStream):
        def __init__(self, fixture):
            self.fixture = fixture

        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"Test answer."}}]}\n\n'
            self.fixture.now += self.fixture.tail
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            yield (
                b"data: "
                + json.dumps({"choices": [], "usage": USAGE}).encode()
                + b"\n\ndata: [DONE]\n\n"
            )


@pytest.fixture
def fixture(monkeypatch):
    target = ScriptedSite()
    phase = load.phase

    def now():
        return target.now

    async def simulated(*args, **kwargs):
        return await phase(*args, **kwargs, now=now, sleep=target.sleep)

    for module in (load, site):
        monkeypatch.setattr(
            module, "time", SimpleNamespace(monotonic=now, time=lambda: 1)
        )
    monkeypatch.setattr(load, "phase", simulated)
    return target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings,failed",
    [
        ({}, set()),
        ({"first": 0.035}, {"first_text"}),
        ({"tail": 0.055}, {"completion", "decode"}),
        ({"tail": 0.035}, {"decode"}),
        ({"stall": 0.15}, {"schedule"}),
        ({"rejected": 1}, set()),
        ({"rejected": 2}, {"success"}),
        ({"mismatch": "completion_tokens"}, {"accounting"}),
        ({"mismatch": "total_tokens"}, {"accounting"}),
        ({"mismatch": "samples"}, {"coverage"}),
    ],
)
async def test_gate(flags, fixture, settings, failed):
    for key, value in settings.items():
        setattr(fixture, key, value)
    args = site.parse_args(flags + ["--min-success-pct", "99"])
    report = await site.check(args, transport=httpx.MockTransport(fixture.handle))
    assert report["passed"] is (not failed), report
    assert {k for k, ok in report["checks"].items() if not ok} == failed
    assert report["completion_tokens"] == 3 * fixture.streams
    assert fixture.reports == 2
    for private in ("Synthetic prompt", "Test answer", "scoped-key", "report-access"):
        assert private not in json.dumps(report)


@pytest.mark.asyncio
async def test_requires_idle_deployment(flags, fixture):
    fixture.streams = 1
    with pytest.raises(site.SiteError, match="busy"):
        await site.check(
            site.parse_args(flags), transport=httpx.MockTransport(fixture.handle)
        )
    assert fixture.reports == fixture.streams == 1


def plan_args(flags, rates, *extra):
    index = flags.index("--rps")
    return site.parse_args(
        [*flags[:index], "--rates", rates, *flags[index + 2 :], *extra]
    )


@pytest.mark.parametrize("rates", ["", "9,10", "10,10", "12,11", "10,NaN", "10,10001"])
def test_plan_rejects_unsafe_rates(flags, rates):
    with pytest.raises(SystemExit):
        plan_args(flags, rates)


def test_plan_bounds_and_conflicts(flags):
    for other in (["--rates", "10"], ["--repeats", "2"]):
        with pytest.raises(SystemExit):
            site.parse_args(flags + other)
    for extra in (["--repeats", "0"], ["--repeats", "17"], ["--seconds", "43201"]):
        with pytest.raises(SystemExit):
            plan_args(flags, "10,11", *extra)


@pytest.mark.asyncio
@pytest.mark.parametrize("miss", [None, 0, 1, 3])
async def test_plan_stops_on_first_miss_and_requires_all_repeats(
    flags, monkeypatch, miss
):
    args = plan_args(flags, "10,11,12", "--repeats", "2")
    seen, pauses = [], []

    async def measure(trial, *, prompts, transport, offset):
        assert offset == sum(seen) * args.seconds
        assert prompts == ["Synthetic prompt", "Second prompt"]
        args.prompts.write_text("Changed during test")
        index = len(seen)
        seen.append(trial.rps)
        return {"passed": index != miss, "on_time_rps": trial.rps - index / 10}

    async def pause(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(site, "check", measure)
    monkeypatch.setattr(site.asyncio, "sleep", pause)
    report = await site.run_plan(args)
    assert report["planned_requests"] == 726
    assert report["prompt_lines"] == 2
    assert seen == [10, 10, 11, 11, 12, 12][: 6 if miss is None else miss + 1]
    assert pauses == [6] * (len(seen) - 1)
    assert args.rps is None
    assert report["passed"] is (miss is None)
    assert report["highest_passed_rps"] == {None: 12, 0: None, 1: None, 3: 10}[miss]
    assert report["on_time_rps_floor"] == {None: 11.5, 0: None, 1: None, 3: 9.9}[miss]


@pytest.mark.asyncio
async def test_on_time_counts_only_replies_meeting_all_three_limits(flags, fixture):
    def handle(req):
        fixture.first = 0.035 if fixture.streams == 0 else 0.01
        fixture.tail = 0.035 if fixture.streams == 1 else 0.02
        return fixture.handle(req)

    report = await site.check(
        site.parse_args(flags), transport=httpx.MockTransport(handle)
    )
    assert report["passed"]
    assert report["success"] == 110
    assert report["on_time"] == 108
    assert report["on_time_rps"] == 9.818181


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "finish,usage,error",
    [
        ("length", USAGE, "unexpected_finish"),
        (None, USAGE, "incomplete"),
        ("stop", None, "missing_usage"),
        ("stop", {**USAGE, "total_tokens": 11}, "invalid_usage"),
        ("stop", {**USAGE, "completion_tokens": 1, "total_tokens": 8}, "short_output"),
        (
            "stop",
            {**USAGE, "completion_tokens_details": {"reasoning_tokens": 1}},
            "reasoning_unsupported",
        ),
    ],
)
async def test_unmeasurable_streams_fail(flags, fixture, finish, usage, error):
    def handle(req):
        if req.method == "GET":
            return fixture.handle(req)
        event = {
            "choices": [{"delta": {"content": "hi"}, "finish_reason": finish}],
            "usage": usage,
        }
        return httpx.Response(
            200, text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n"
        )

    report = await site.check(
        site.parse_args(flags), transport=httpx.MockTransport(handle)
    )
    assert not report["passed"]
    assert not report["checks"]["integrity"]
    assert report["errors"] == {error: 110}
    assert report["completion_tokens"] == report["success"] == 0


@pytest.mark.asyncio
async def test_long_site_reply_allows_frame_overhead_but_stays_bounded():
    # Larger than the echo fixture's byte limit because each token has a JSON envelope.
    chunk = json.dumps(
        {"model": "x" * 100, "choices": [{"delta": {"content": " token"}}]}
    )
    body = f"data: {chunk}\n\n" * 1024 + (
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":{"completion_tokens":1024}}\n\ndata: [DONE]\n\n'
    )
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    counts = []

    def measure(_, usage):
        counts.append(usage["completion_tokens"])

    async with httpx.AsyncClient(
        transport=transport, base_url="https://example.test"
    ) as client:
        for limit, expected in [(1024, None), (32, "oversized_stream")]:
            _, error = await load.attempt(
                client, "chat", "hello", measure=measure, max_tokens=limit
            )
            assert error == expected
    assert counts == [1024]
