"""Exercise the operator overview against an isolated PostgreSQL schema."""

import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from api_gateway.management import insights
from tests.api_gateway.test_management_insights import _make_request

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("status", [401, 403, 400, 422])
async def test_reject_before_query(status):
    request = _make_request(with_user=status != 401)
    if status == 403:
        request.state.user.permissions = []
    if status == 400:
        request.state.user.org_id = None
    db = AsyncMock()
    with pytest.raises(HTTPException) as error:
        await insights.get_insights_performance(
            request, minutes=120 if status == 422 else 60, db=db
        )
    assert error.value.status_code == status
    db.execute.assert_not_awaited()


@pytest.mark.parametrize("minutes,seconds", [(15, 30), (60, 60), (1440, 1800)])
async def test_empty_window_has_no_invented_measurements(minutes, seconds):
    db = AsyncMock()
    db.execute.return_value = Mock()
    # PostgreSQL emits a single aggregate row for ROLLUP on an empty window.
    db.execute.return_value.all.return_value = [
        Mock(
            bucket_start=None,
            models=None,
            on_time_streams=0,
            p95_ttft_ms=None,
            p95_tpot_ms=None,
            p50_decode_tokens_per_second=None,
        )
    ]
    report = await insights.get_insights_performance(_make_request(), minutes, db=db)
    assert report.end_time - report.start_time == timedelta(minutes=minutes)
    assert report.interval_seconds == seconds
    assert report.models == report.buckets == []
    assert report.targets.on_time_streams == 0
    assert report.p95_ttft_ms is None
    assert report.p95_tpot_ms is None
    assert report.p50_decode_tokens_per_second is None
    assert report.model_dump(mode="json")["end_time"].endswith("+00:00")
    db.execute.assert_awaited_once()


@pytest_asyncio.fixture
async def report_db():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is required")
    engine = create_async_engine(
        dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    try:
        async with engine.connect() as db:
            await db.execute(text("SET LOCAL search_path TO pg_temp"))
            await db.execute(
                text("""
                CREATE TEMP TABLE model_deployments (deployment_id int, org_id text)
            """)
            )
            await db.execute(
                text("""
                INSERT INTO model_deployments VALUES (1, 'org-123'), (2, 'other')
            """)
            )
            yield db
    finally:
        await engine.dispose()


async def test_postgres_model_scope_and_first_token_measurements(
    monkeypatch, report_db
):
    start = datetime(2026, 10, 1, 12, 4, 7, 123000)
    monkeypatch.setattr(insights, "utcnow_naive", lambda: start + timedelta(minutes=15))
    monkeypatch.setattr(insights.settings, "target_first_token_ms", 100)
    monkeypatch.setattr(insights.settings, "target_first_token_pct", 92)
    monkeypatch.setattr(insights.settings, "target_success_pct", 99.93)

    db = report_db
    # Only the columns needed to serve the charts exist here. Fetching
    # prompts or addresses would fail this query.
    await db.execute(
        text("""
        CREATE TEMP TABLE inference_logs (
          deployment_id int, model text, created_at timestamp, status_code int,
          ttft_ms int, prompt_tokens int, completion_tokens int,
          latency_ms int, is_streaming boolean
        )
    """)
    )
    await db.execute(
        text("""
        INSERT INTO inference_logs
        SELECT deployment, model, CAST(:start AS timestamp) + offset_s * interval '1s',
               status, ttft, prompt, completion, ttft + 100, ttft IS NOT NULL
        FROM (VALUES
          (1, 'early', -1,  200, 100, 9, 9),
          (1, 'alpha',  0,  200, 100, 3, 1),
          (1, 'alpha',  1,  200, 200, 4, 2),
          (1, 'alpha',  2,  500, NULL, NULL, NULL),
          (1, 'beta',   3,  200,  10, 7, 8),
          (1, 'alpha', 30,  200, NULL, NULL, NULL),
          (1, 'beta', 899,  200,  20, 2, 3),
          (1, 'late', 900,  200,  10, 9, 9),
          (2, 'private', 0, 200,  10, 9, 9),
          (2, 'alpha',  0,  200,  10, 9, 9)
        ) AS r(deployment, model, offset_s, status, ttft, prompt, completion)
    """),
        {"start": start},
    )

    async def query(model=None):
        return await insights.get_insights_performance(
            _make_request(), minutes=15, model=model, db=db
        )

    report = await query("alpha")
    assert report.models == ["alpha", "beta"]
    assert report.p95_ttft_ms == 195
    assert report.p95_tpot_ms == 100
    assert report.p50_decode_tokens_per_second == 10
    assert report.targets.model_dump() == {
        "success_pct": 99.93,
        "first_token_ms": 100,
        "first_token_pct": 92,
        "on_time_streams": 1,
    }
    first, second = report.buckets
    assert first.model_dump() == {
        "bucket_start": start,
        "requests": 3,
        "failed_requests": 1,
        "streaming_requests": 2,
        "server_errors": 1,
        "rate_limited_requests": 0,
        "ttft_samples": 2,
        "decode_samples": 1,
        "on_time_streams": 1,
        "p95_ttft_ms": 195,
        "p95_tpot_ms": 100,
        "prompt_tokens": 7,
        "completion_tokens": 3,
    }
    assert second.bucket_start == start + timedelta(seconds=30)
    assert second.p95_ttft_ms is None and second.ttft_samples == 0
    assert second.p95_tpot_ms is None and second.decode_samples == 0
    assert second.prompt_tokens == second.completion_tokens == 0
    combined = await query()
    assert [row.requests for row in combined.buckets] == [4, 1, 1]
    assert combined.targets.on_time_streams == 3
    # Exact percentiles across streams, independent of bucket sizes.
    assert combined.p95_ttft_ms == pytest.approx(185)
    assert combined.p95_tpot_ms == pytest.approx(95)
    assert combined.p50_decode_tokens_per_second == 20
    absent = await query("ALPHA")
    assert absent.buckets == [] and absent.models == report.models
    assert absent.p95_ttft_ms is None and absent.p95_tpot_ms is None
    assert absent.p50_decode_tokens_per_second is None
    await db.execute(text("TRUNCATE inference_logs"))
    empty = await query()
    assert empty.buckets == empty.models == []
    assert empty.p95_ttft_ms is None and empty.p95_tpot_ms is None


async def test_decode_rate_averages_only_measured_successful_streams(
    report_db, monkeypatch
):
    await report_db.execute(
        text("""
        CREATE TEMP TABLE inference_logs AS
        SELECT row_number() OVER () AS id, 1 AS deployment_id, model,
               timestamp '2026-10-01' + hr * interval '1 hour' AS created_at,
               status_code, is_streaming, latency_ms, ttft_ms, completion_tokens,
               0 AS prompt_tokens, completion_tokens AS total_tokens, 7.5 AS tokens_per_second
        FROM (VALUES
          ('demo', 0, 200, true,  1100, 100,  11),
          ('demo', 0, 200, true,  2000,   0,  81),
          ('demo', 0, 429, true,   500, 100, 501),
          ('demo', 0, 503, true,   500, 100, 501),
          ('demo', 0, 200, false,  500, 100, 501),
          ('demo', 1, 200, true,   500, NULL, 21),
          ('demo', 1, 200, true,   500,  -1,  21),
          ('demo', 1, 200, true,   500, 500,  21),
          ('demo', 1, 200, true,   500, 600,  21),
          ('demo', 1, 200, true,   500, 100,   1),
          ('demo', 1, 200, true,   500, 100, NULL),
          ('demo', 1, 200, true,   NULL,100,  21),
          ('demo',24, 200, true,    20,  19, 100),
          ('large',0, 200, true,    20,  19, 2147483647)
        ) AS r(model, hr, status_code, is_streaming, latency_ms, ttft_ms, completion_tokens)
    """)
    )
    params = dict(
        request=_make_request(),
        start_time=datetime(2026, 10, 1),
        end_time=datetime(2026, 10, 2),
        model="demo",
        deployment_id=None,
        deployment_type="all",
        ip_address=None,
        status="all",
        db=report_db,
    )
    summary = await insights.get_insights_summary(**params)
    assert summary.totals.requests == 12
    assert summary.totals.streaming_requests == 11
    assert summary.totals.server_errors == summary.totals.rate_limited_requests == 1
    assert summary.ttft_ms.samples == 6
    assert summary.ttft_ms.p95 == pytest.approx(400)
    assert summary.throughput.requests_per_minute == pytest.approx(12 / 1440)
    assert summary.throughput.tokens_per_second == pytest.approx(
        summary.totals.completion_tokens / 86400
    )
    # The two valid streams delivered 10 and 40 tokens/s after the first token.
    assert summary.throughput.avg_decode_tokens_per_second == 25
    assert summary.throughput.p95_tpot_ms == pytest.approx(96.25)
    assert summary.throughput.decode_samples == 2
    assert summary.throughput.avg_tokens_per_second == 7.5
    series = await insights.get_insights_timeseries(**params, granularity="hour")
    first, second = series.buckets
    assert first.avg_ttft_ms == 50
    assert first.avg_decode_tokens_per_second == 25
    assert second.avg_decode_tokens_per_second is None

    monkeypatch.setattr(insights, "utcnow_naive", lambda: datetime(2026, 10, 1, 0, 15))
    report = await insights.get_insights_performance(
        _make_request(), minutes=15, model="demo", db=report_db
    )
    (bucket,) = report.buckets
    assert bucket.requests == 5 and bucket.streaming_requests == 4
    assert bucket.rate_limited_requests == bucket.server_errors == 1
    assert bucket.ttft_samples == bucket.decode_samples == 2
    assert report.p95_ttft_ms == 95
    assert report.p95_tpot_ms == pytest.approx(96.25)
    # The median of per-stream rates differs from the reciprocal of median TPOT.
    assert report.p50_decode_tokens_per_second == 25

    params["status"] = "error"
    failed = await insights.get_insights_summary(**params)
    assert failed.ttft_ms.samples == 0 and failed.ttft_ms.p95 is None
    assert failed.targets.on_time_streams == 0
    assert failed.throughput.p95_tpot_ms is None
    assert failed.throughput.avg_decode_tokens_per_second is None
    assert failed.throughput.decode_samples == 0

    params.update(status="all", model="large")
    large = await insights.get_insights_summary(**params)
    assert large.throughput.avg_decode_tokens_per_second == 2_147_483_646_000
