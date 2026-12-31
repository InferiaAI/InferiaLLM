"""Synthetic clocks and HTTP transports only. No simulator or network needed."""

import asyncio
import json

import httpx
import pytest

from scripts.smoke import inference_load as load


class Clock:
    def __init__(self, stall=0):
        self.value = 0.0
        self.stall = stall
        self.ticks = 0
        self.finished = asyncio.Event()

    def now(self):
        return self.value

    async def sleep(self, delay):
        wake = self.value + delay + self.stall
        await asyncio.sleep(0)
        self.ticks += 1
        self.value = max(self.value, wake)
        self.stall = 0
        if self.value >= 1:
            self.finished.set()


def test_histogram_memory_and_threshold():
    samples = load.Histogram()
    assert samples.percentiles() == {}
    for count in (500_000, 500_001):
        samples.record(count / 1_000_000, threshold_ms=500)
    assert samples.percentiles()["p50"] == 500
    assert samples.percentiles()["p99"] > 500
    for us in range(1_000_000, 1_020_000):
        samples.record(us / 1_000_000)
    assert samples.total() == 20_002
    assert len(samples) < 30
    assert 1019 <= samples.percentiles()["p99"] <= 1022


@pytest.mark.asyncio
async def test_long_stall_skips_a_billion_slots_then_recovers(monkeypatch):
    clock = Clock(stall=1_000_000)
    sent = []

    async def instant(client, model, message):
        sent.append(message)
        return clock.now(), None

    monkeypatch.setattr(load, "attempt", instant)
    args = load.parse_args(["--p99-ms", "100"])
    result, _ = await load.phase(
        None, args, 1000, 1_000_000, now=clock.now, sleep=clock.sleep
    )
    assert clock.ticks == 2 and not sent
    assert result["errors"] == {"scheduler_lag": 1_000_000_000}
    assert result["attempted"] == result["success"] == 0
    assert result["dropped"] == result["scheduled"]
    assert result["scheduler_max_lag_ms"] == 1_000_000_000
    assert not result["passed"]
    recovery, _ = await load.phase(None, args, 4, 1, now=clock.now, sleep=clock.sleep)
    assert recovery["passed"] and not recovery["errors"]
    assert recovery["peak_outstanding"] == 1
    assert recovery["completed_rps"] == len(set(sent)) == 4


@pytest.mark.asyncio
async def test_partial_stall_does_not_replay_expired_arrivals(monkeypatch):
    clock = Clock(stall=0.625)
    sent = []

    async def instant(*_):
        sent.append(clock.now())
        return clock.now(), None

    monkeypatch.setattr(load, "attempt", instant)
    result, _ = await load.phase(
        None, load.parse_args([]), 4, 1, now=clock.now, sleep=clock.sleep
    )
    assert sent == [0.625, 0.75]
    assert result["dropped"] == 2
    assert result["success"] == result["attempted"] == 2
    assert result["client_lag_ms"]["p99"] >= 125
    assert not result["passed"]


@pytest.mark.asyncio
async def test_capacity_never_queues_and_counts_as_failure(monkeypatch):
    clock = Clock()
    active = 0

    async def blocked(*_):
        nonlocal active
        active += 1
        assert active <= 2
        await clock.finished.wait()
        active -= 1
        return clock.now(), None

    monkeypatch.setattr(load, "attempt", blocked)
    args = load.parse_args(["--concurrency", "2"])
    result, hist = await load.phase(None, args, 8, 1, now=clock.now, sleep=clock.sleep)
    assert active == 0
    assert result["errors"] == {"client_capacity": 6}
    assert result["dropped"] == 6
    assert result["peak_outstanding"] == result["attempted"] == 2
    assert hist["client_lag_ms"].total() == 2
    assert not result["passed"]


@pytest.mark.parametrize(
    "url",
    [
        "http://fixture.test/inf",
        "https://secret@fixture.test",
        "https://fixture.test/inf?debug",
        "https://fixture.test/#head",
        "https://fixture.test/v1",
        "https://fixture.test:0/inf",
        "https://fixture.test\\@other.test",
        "https://",
    ],
)
def test_remote_requires_verified_https_origin_or_inference_base(url):
    with pytest.raises(SystemExit):
        load.parse_args(["--simulator-url", url, "--authorize-remote-simulator"])


def test_cli_is_local_by_default():
    args = load.parse_args([])
    assert args.base_url == "http://127.0.0.1:8000/inf"
    assert load.parse_args(["--port", "9000"]).base_url == "http://127.0.0.1:9000/inf"
    for flags in (
        ["--simulator-url", "https://fixture.test"],
        ["--authorize-remote-simulator"],
        ["--phases", "0x2"],
        ["--concurrency", "0"],
        ["--phases", "broken"],
        ["--report", "out.jsonl"],
        ["--p99-ms", "0"],
    ):
        with pytest.raises(SystemExit):
            load.parse_args(flags)


@pytest.mark.asyncio
async def test_remote_preflight_rejects_redirect_without_measured_traffic(
    monkeypatch, capsys
):
    calls = []
    original = httpx.AsyncClient

    def redirect(req):
        calls.append(req.url)
        return httpx.Response(302, headers={"location": "https://another.test/"})

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        assert kwargs["verify"] is True
        return original(transport=httpx.MockTransport(redirect), **kwargs)

    monkeypatch.setenv("INFERIA_API_KEY", "private-test-key")
    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    status = await load.main(
        [
            "--simulator-url",
            "https://fixture.test/inf/",
            "--authorize-remote-simulator",
            "--phases",
            "2x2",
        ]
    )
    assert status == 1 and calls == [
        httpx.URL("https://fixture.test/inf/v1/chat/completions")
    ]
    out = capsys.readouterr()
    assert not out.out and "http_302" in out.err and "private-test-key" not in out.err


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,label",
    [
        (
            b'data: {"choices":[{"delta":{"content":"echo"}}]}\r\n\r\ndata: [DONE]\r\n',
            None,
        ),
        (
            b'data: {"choices":[{"delta":{"content":"other"}}]}\ndata: [DONE]\n',
            "echo_mismatch",
        ),
        (b'data: {"error":"secret error"}\n', "stream_error"),
        (b"data: [DONE]\n", "incomplete"),
        (b"data: [DONE]\ndata: [DONE]\n", "data_after_done"),
        (b"data: malformed private body\n", "invalid_event"),
        (b"x" * (load.MAX_STREAM_BYTES + 1), "oversized_stream"),
    ],
)
async def test_bounded_stream_and_fixed_error_labels(body, label):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    async with httpx.AsyncClient(
        transport=transport, base_url="https://fixture.test"
    ) as client:
        first, error = await load.attempt(client, "model", "echo")
        assert error == label
        assert (first is not None) == (label is None)


@pytest.mark.asyncio
async def test_timeouts_are_redacted(monkeypatch):
    async def timeout(*_):
        raise httpx.ReadTimeout("sensitive upstream detail")

    monkeypatch.setattr(load, "request", timeout)
    assert await load.attempt(None, "model", "echo") == (None, "timeout")


@pytest.mark.asyncio
async def test_reports_merge_distributions_without_averaging_percentiles(
    monkeypatch, tmp_path, capsys
):
    measure = load.phase
    clock = Clock()

    async def fast_phase(client, args, rate, duration):
        return await measure(
            client, args, rate, duration, now=clock.now, sleep=clock.sleep
        )

    async def timed(*_):
        # Only the smaller generator misses its threshold.
        elapsed = 0.05 if clock.value < 1 else 0.001
        clock.value += elapsed
        return clock.now(), None

    monkeypatch.setattr(load, "phase", fast_phase)
    monkeypatch.setattr(load, "attempt", timed)
    monkeypatch.setenv("INFERIA_API_KEY", "private-test-key")
    reports = []
    for name, rate, code in (("one", 1, 1), ("two", 128, 0)):
        path = tmp_path / f"{name}.jsonl"
        reports.append(str(path))
        status = await load.main(
            [
                "--phases",
                f"{rate}x1",
                "--p99-ms",
                "10",
                "--generator-id",
                name,
                "--run-id",
                "run1",
                "--report",
                str(path),
            ]
        )
        assert status == code
        row = json.loads(capsys.readouterr().out)
        assert "histograms_us" not in row and row["success"] == rate
        assert "private-test-key" not in path.read_text()
    monkeypatch.delenv("INFERIA_API_KEY")
    assert await load.main(["--merge", *reports]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["success"] == summary["scheduled"] == 129
    assert summary["target_rps"] == 129
    assert summary["ttft_ms"]["p99"] < 2
    assert summary["generators"] == 2 and not summary["passed"]
    assert "peak_outstanding_upper_bound" in summary
    with pytest.raises(ValueError, match="Repeated"):
        load.merge([tmp_path / "one.jsonl"] * 2)
    path = tmp_path / "two.jsonl"
    data = json.loads(path.read_text())
    data["phase_count"] = 2
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="incomplete"):
        load.merge([path])


@pytest.mark.asyncio
async def test_cancellation_drains_inflight_tasks(monkeypatch):
    started, closed = asyncio.Event(), asyncio.Event()

    async def waiting(*_):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    monkeypatch.setattr(load, "attempt", waiting)
    task = asyncio.create_task(load.phase(None, load.parse_args([]), 1, 2))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()


@pytest.mark.asyncio
async def test_report_file_cannot_overwrite_existing_results(monkeypatch, tmp_path):
    path = tmp_path / "result.jsonl"
    path.write_text("keep this")
    monkeypatch.setenv("INFERIA_API_KEY", "private-test-key")
    with pytest.raises(SystemExit, match="new, writable report path"):
        await load.main(["--run-id", "example", "--report", str(path)])
    assert path.read_text() == "keep this"
