"""Check prefix reuse, per-stream accounting and outage windows offline."""

from functools import partial
from io import StringIO
import json
from types import SimpleNamespace

import httpx
import pytest

from scripts.smoke import fleet_load as fleet
from scripts.smoke import inference_load as load
from .test_load_probe import Clock


URL = "http://127.0.0.1:8000/inf/v1/chat/completions"
FLAGS = ["--rps", "4", "--seconds", "2", "--url", URL]


@pytest.mark.parametrize(
    "flags",
    [
        ["--url", "http://127.0.0.1@elsewhere.test/v1/chat/completions"],
        ["--url", URL + "?secret"],
        ["--url", URL.replace("8000", "0")],
        ["--url", URL.replace("127.0.0.1", "remote.test")],
        ["--timeout", "nan"],
        ["--max-inflight", "0"],
        ["--prefix-words", "257"],
        ["--prefixes", "0"],
        ["--prefix-offset", "-1"],
    ],
)
def test_rejects_nonlocal_targets_and_invalid_bounds(flags):
    with pytest.raises(SystemExit):
        fleet.parse_args(FLAGS + flags)


def test_disjoint_engine_seeds_cover_each_routed_prefix_once():
    def prefixes(offset, count, nonce):
        args = fleet.parse_args(
            FLAGS + ["--prefixes", str(count), "--prefix-offset", str(offset)]
        )
        return {fleet.prompt(args, nonce, i).split()[0] for i in range(count)}

    left = prefixes(0, 48, "a" * 16)
    right = prefixes(48, 48, "b" * 16)
    assert left.isdisjoint(right)
    assert left | right == prefixes(0, 96, "c" * 16)


def test_mixed_load_rotates_stable_prefixes_but_every_echo_is_unique():
    args = fleet.parse_args(FLAGS + ["--pattern", "mixed", "--prefixes", "2"])
    messages = [
        fleet.prompt(args, nonce, i) for nonce in ("a" * 16, "b" * 16) for i in range(8)
    ]
    assert len(set(messages)) == 16
    hot, cold = messages[::2], messages[1::2]
    assert len({m[:512] for m in hot}) == 2
    assert hot[0][:512] == hot[2][:512] == hot[4][:512]
    assert len({m.split()[0] for m in cold}) == 8
    assert len({len(m) for m in messages}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("faults", [False, True])
async def test_echo_and_cache_evidence_survive_failures(monkeypatch, faults):
    clock = Clock(stall=0.25 if faults else 0)
    monkeypatch.setattr(
        load, "time", SimpleNamespace(monotonic=clock.now, time=lambda: 1)
    )
    monkeypatch.setattr(
        load, "phase", partial(load.phase, now=clock.now, sleep=clock.sleep)
    )
    if faults:
        monkeypatch.setenv("INFERIA_API_KEY", "scoped-secret")
    else:
        monkeypatch.delenv("INFERIA_API_KEY", raising=False)

    def echo(request):
        assert str(request.url) == URL
        expected = "Bearer scoped-secret" if faults else None
        assert request.headers.get("authorization") == expected
        payload = json.loads(request.content)
        assert payload["stream_options"]["include_usage"] is True
        text = payload["messages"][0]["content"]
        index = int(text.split()[-1])
        assert len(text.split()) < payload["max_tokens"]
        clock.value += 0.01
        if faults and index == 1:
            return httpx.Response(503)
        if faults and index == 4:
            text = "wrong request"
        usage = {
            "prompt_tokens": 80,
            "completion_tokens": 67,
            "total_tokens": 147,
            "prompt_tokens_details": {
                "cached_tokens": 81 if faults and index == 5 else 64
            },
        }
        choice = {"delta": {"content": text}, "finish_reason": "stop"}
        events = [{"choices": [choice]}, {"choices": [], "usage": usage}]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
        return httpx.Response(200, text=body + "data: [DONE]\n\n")

    row = await fleet.run(fleet.parse_args(FLAGS), transport=httpx.MockTransport(echo))
    assert row["passed"] is not faults
    assert row["scheduled"] == 8
    assert 10 <= row["ttft_ms"]["p99"] <= 10.02  # Histogram upper bound.
    assert row["success"] == (4 if faults else 8)
    assert row["prompt_tokens"] == 80 * row["success"]
    assert row["completion_tokens"] == 67 * row["success"]
    assert row["cached_tokens"] == 64 * row["success"]
    assert row["cache_hit_pct"] == 80
    assert row["failures_by_second"] == ({0: 2, 1: 2} if faults else {})
    assert "scoped-secret" not in json.dumps(row)
    if faults:
        assert row["errors"] == {
            "scheduler_lag": 1,
            "http_503": 1,
            "echo_mismatch": 1,
            "invalid_usage": 1,
        }


@pytest.mark.parametrize(
    "error,second,expected",
    [
        ("stream_error", 13, True),
        ("http_502", 14, True),
        ("http_502", 25, False),
        ("transport", 13, False),
        ("scheduler_lag", 13, False),
        ("echo_mismatch", 13, False),
    ],
)
def test_only_count_interruptions_during_the_deliberate_stop(error, second, expected):
    from scripts.smoke.fleet_run import expected_interruptions

    row = dict(
        started_unix=100,
        errors={error: 1},
        failures_by_second={str(second): 1},
        success=999,
        scheduled=1000,
        ttft_ms={"p99": 80},
        p99_limit_ms=2000,
    )
    assert not expected_interruptions(row, None)
    assert expected_interruptions(row, (113, 114)) is expected
    assert not expected_interruptions({**row, "success": 980}, (113, 114))


def test_quota_check_rejects_unrelated_permission_failure():
    from kubernetes import client
    from scripts.smoke.fleet_run import verify_quota

    def reject(namespace, body, dry_run):
        assert namespace == "inferia-models" and dry_run == "All"
        assert body["spec"]["containers"][0]["resources"]["limits"] == {
            "nvidia.com/gpu": "1"
        }
        error = client.ApiException(status=403)
        error.body = "RBAC: forbidden"
        raise error

    with pytest.raises(client.ApiException):
        verify_quota(SimpleNamespace(create_namespaced_pod=reject), "simulator")


@pytest.mark.parametrize("total", [4, 40, 44, 80, 84, 120, 2000])
def test_client_rates_preserve_the_requested_total(total):
    from scripts.smoke.fleet_run import client_rates

    rates = client_rates(total, 4)
    assert min(rates) > 0 and sum(rates) * 4 == total
    assert max(rates) - min(rates) <= 1


def test_a_missed_start_preserves_the_other_clients_results(capsys):
    from scripts.smoke.fleet_run import collect, met_targets

    def job(passed):
        row = dict(
            scheduled=20,
            attempted=19 + passed,
            success=19 + passed,
            dropped=int(not passed),
            passed=passed,
        )
        process = SimpleNamespace(wait=lambda timeout: None, returncode=int(not passed))
        return process, StringIO(json.dumps(row)), 0

    rows = collect([job(False), job(True), job(True), job(True)])
    assert len(rows) == 4
    assert "'success': 79" in capsys.readouterr().out
    assert not met_targets(rows)
