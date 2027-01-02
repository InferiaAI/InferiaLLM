"""Lab accounting against local phase files, without real traffic or services."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from scripts.smoke import inference_load, lab


def measurement(tmp_path, *, drops=0, failed=0, slow=False):
    plan = inference_load.parse_args(["--phases", "20x10,100x60", "--p99-ms", "500"])
    path = tmp_path / "load.jsonl"
    with path.open("w") as output:
        for index, (rate, seconds) in enumerate(plan.phases, 1):
            errors = {}
            if index == 2:
                if drops:
                    errors["scheduler_lag"] = drops
                if failed:
                    errors["timeout"] = failed
            target = rate * seconds
            success = target - sum(errors.values())
            samples = {
                "ttft_ms": inference_load.Histogram(
                    {550000 if slow else 1000: success}
                ),
                "end_to_end_ms": inference_load.Histogram({600000: success}),
                "client_lag_ms": inference_load.Histogram(
                    {100: target - errors.get("scheduler_lag", 0)}
                ),
            }
            summary = inference_load.summarize(
                {
                    "phase": index,
                    "phase_count": len(plan.phases),
                    "target_rps": rate,
                    "seconds": seconds,
                    "scheduled": target,
                    "errors": errors,
                    "elapsed_seconds": seconds,
                    "started_unix": 10,
                    "peak_outstanding": 2,
                    "scheduler_max_lag_ms": 1,
                    "p99_limit_ms": plan.p99_ms,
                    "model": plan.model,
                    "generator_id": "one",
                    "run_id": "lab",
                },
                samples,
            )
            print(json.dumps({**summary, "histograms_us": samples}), file=output)
    return path, plan


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options,successful,reason",
    [
        ({"drops": 1}, 6199, "unsubmitted 1, failed attempts 0"),
        ({"failed": 2}, 6198, "unsubmitted 0, failed attempts 2"),
        ({"drops": 3, "failed": 2}, 6195, "unsubmitted 3, failed attempts 2"),
        ({"slow": True}, 6200, "First-token p99 limit 500 ms"),
    ],
)
async def test_probe_failure_survives_correct_usage(
    tmp_path, monkeypatch, capsys, options, successful, reason
):
    path, plan = measurement(tmp_path, **options)
    reconcile = AsyncMock(return_value=10000)
    monkeypatch.setattr(lab, "reconcile", reconcile)
    with pytest.raises(SystemExit, match="Usage matched successful streams"):
        await lab.verify_load({}, path, plan, 1)
    reconcile.assert_awaited_once_with({}, successful)
    err = capsys.readouterr().err
    assert reason in err and "Usage mismatch" not in err
    if options.get("drops"):
        assert "scheduler_lag" in err


@pytest.mark.asyncio
async def test_missing_record_still_fails_after_one_drop(tmp_path, monkeypatch, capsys):
    path, plan = measurement(tmp_path, drops=1)
    db, cache = MagicMock(), MagicMock()
    db.fetchrow = AsyncMock(return_value=(6198, 10000, 0, 0, 0, 6199, 10000, 0))
    db.close = AsyncMock()
    cache.scan_iter.side_effect = lambda pattern: [pattern]
    cache.get.side_effect = lambda key: 6199 if key.endswith("requests") else 10000
    monkeypatch.setattr(lab.asyncpg, "connect", AsyncMock(return_value=db))
    monkeypatch.setattr(lab.redis, "Redis", lambda **kwargs: cache)
    monkeypatch.setattr(lab.asyncio, "sleep", AsyncMock())
    env = dict(
        DATABASE_URL="local", REDIS_PORT="1", REDIS_DB="0", REDIS_PASSWORD="test"
    )
    with pytest.raises(
        SystemExit, match=r"Usage mismatch.*6199 successes.*logs 6198/"
    ):
        await lab.verify_load(env, path, plan, 1)
    assert "unsubmitted 1" in capsys.readouterr().err
    db.close.assert_awaited_once()
    cache.close.assert_called_once()


@pytest.mark.asyncio
async def test_partial_usage_is_counted_separately_from_completed_streams(monkeypatch):
    db, cache = MagicMock(), MagicMock()
    db.fetchrow = AsyncMock(return_value=(7, 700, 2, 1, 30, 8, 730, 0))
    db.close = AsyncMock()
    cache.scan_iter.side_effect = lambda pattern: [pattern]
    cache.get.side_effect = lambda key: 8 if key.endswith("requests") else 730
    monkeypatch.setattr(lab.asyncpg, "connect", AsyncMock(return_value=db))
    monkeypatch.setattr(lab.redis, "Redis", lambda **kwargs: cache)
    monkeypatch.setattr(lab.asyncio, "sleep", AsyncMock())
    env = dict(DATABASE_URL="local", REDIS_PORT="1", REDIS_DB="0", REDIS_PASSWORD="test")
    assert await lab.reconcile(env, 7, failures=2) == 700
    with pytest.raises(SystemExit, match="Usage mismatch"):
        await lab.reconcile(env, 7, failures=1)


@pytest.mark.asyncio
async def test_complete_plan_required_before_reconciliation(tmp_path, monkeypatch):
    path, plan = measurement(tmp_path)
    reconcile = AsyncMock(return_value=10000)
    monkeypatch.setattr(lab, "reconcile", reconcile)
    assert await lab.verify_load({}, path, plan, 0) == 10000
    reconcile.assert_awaited_once_with({}, 6200)
    path.write_text(path.read_text().splitlines()[0])
    with pytest.raises(SystemExit, match="Incomplete or invalid load report"):
        await lab.verify_load({}, path, plan, 1)
    assert reconcile.await_count == 1
