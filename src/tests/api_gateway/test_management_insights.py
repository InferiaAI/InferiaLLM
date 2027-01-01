from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api_gateway.management.deployments import get_all_inference_logs, get_deployment_logs
from api_gateway.management.insights import (
    get_insights_filters,
    get_insights_logs,
    get_insights_summary,
    get_insights_timeseries,
    get_insights_top_ips,
)
from api_gateway.schemas.auth import UserContext


def _make_request(with_user: bool = True) -> Request:
    request = Request(
        {"type": "http", "method": "GET", "path": "/management/insights", "headers": []}
    )
    if with_user:
        request.state.user = UserContext(
            user_id="user-1",
            username="user@example.com",
            email="user@example.com",
            roles=["admin"],
            permissions=["deployment:list"],
            org_id="org-123",
            quota_limit=1000,
            quota_used=0,
            is_active=True,
        )
    return request


def _make_log(log_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=log_id,
        deployment_id=str(uuid4()),
        user_id="user-1",
        model="llama3",
        ip_address="203.0.113.10",
        request_payload=None,
        latency_ms=150,
        ttft_ms=60,
        tokens_per_second=31.5,
        prompt_tokens=12,
        completion_tokens=30,
        total_tokens=42,
        status_code=200,
        error_message=None,
        is_streaming=False,
        applied_policies=["rate_limit"],
        created_at=datetime.now(timezone.utc),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_insights_summary_requires_authenticated_user():
    request = _make_request(with_user=False)
    db = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await get_insights_summary(
            request=request,
            start_time=_now() - timedelta(days=1),
            end_time=_now(),
            deployment_id=None,
            model=None,
            status="all",
            db=db,
        )

    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_insights_summary_requires_permission(monkeypatch):
    request = _make_request()
    db = AsyncMock()

    def _deny(*args, **kwargs):
        raise HTTPException(status_code=403, detail="denied")

    monkeypatch.setattr(
        "api_gateway.management.insights.authz_service.require_permission",
        _deny,
    )

    with pytest.raises(HTTPException) as exc:
        await get_insights_summary(
            request=request,
            start_time=_now() - timedelta(days=1),
            end_time=_now(),
            deployment_id=None,
            model=None,
            status="all",
            db=db,
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_summary_query_includes_org_scope_and_status_filter(monkeypatch):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", "true")
    request = _make_request()
    db = AsyncMock()
    result = MagicMock()
    result.first.return_value = SimpleNamespace(
        requests=5,
        successful_requests=4,
        failed_requests=1,
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        avg_latency_ms=120.0,
    )
    db.execute.return_value = result

    await get_insights_summary(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        ip_address="203.0.113.10",
        status="error",
        db=db,
    )

    stmt = db.execute.call_args.args[0]
    stmt_str = str(stmt)
    assert "model_deployments.org_id" in stmt_str
    assert "inference_logs.status_code >=" in stmt_str
    assert "inference_logs.ttft_ms" in stmt_str
    assert "inference_logs.ip_address" in stmt_str


@pytest.mark.asyncio
async def test_time_filter_validation_and_max_range():
    request = _make_request()
    db = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await get_insights_summary(
            request=request,
            start_time=_now() - timedelta(days=91),
            end_time=_now(),
            deployment_id=None,
            model=None,
            status="all",
            db=db,
        )

    assert exc.value.status_code == 400
    assert "maximum allowed range is 90 days" in exc.value.detail


@pytest.mark.asyncio
async def test_summary_handles_mixed_latency_and_zero_defaults():
    request = _make_request()
    db = AsyncMock()
    result = MagicMock()
    result.first.return_value = SimpleNamespace(
        requests=2,
        successful_requests=2,
        failed_requests=0,
        prompt_tokens=20,
        completion_tokens=40,
        total_tokens=60,
        avg_latency_ms=140.5,
        avg_tokens_per_second=20.0,
    )
    db.execute.return_value = result

    response = await get_insights_summary(
        request=request,
        start_time=_now() - timedelta(hours=2),
        end_time=_now(),
        deployment_id=None,
        model=None,
        status="all",
        db=db,
    )

    assert response.totals.requests == 2
    assert response.latency_ms.avg == 140.5
    assert response.throughput.tokens_per_second > 0
    assert response.throughput.avg_tokens_per_second == 20.0


@pytest.mark.asyncio
async def test_timeseries_bucket_ordering_and_granularity(monkeypatch):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", "true")
    request = _make_request()
    db = AsyncMock()
    result = MagicMock()
    result.all.return_value = [
        SimpleNamespace(
            bucket_start=datetime(2026, 2, 10, 10, 0, 0),
            requests=4,
            failed_requests=1,
            successful_requests=3,
            prompt_tokens=30,
            completion_tokens=70,
            total_tokens=100,
            avg_latency_ms=90.0,
        ),
        SimpleNamespace(
            bucket_start=datetime(2026, 2, 10, 11, 0, 0),
            requests=2,
            failed_requests=0,
            successful_requests=2,
            prompt_tokens=10,
            completion_tokens=50,
            total_tokens=60,
            avg_latency_ms=80.0,
        ),
    ]
    db.execute.return_value = result

    response = await get_insights_timeseries(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        ip_address="203.0.113.10",
        status="all",
        granularity="hour",
        db=db,
    )

    stmt = db.execute.call_args.args[0]
    stmt_str = str(stmt)
    assert "date_trunc" in stmt_str
    assert "inference_logs.ttft_ms" in stmt_str
    assert "inference_logs.ip_address" in stmt_str
    assert response.granularity == "hour"
    assert len(response.buckets) == 2
    assert response.buckets[0].success_rate == 75.0


@pytest.mark.asyncio
async def test_logs_pagination_and_limit_clamping(monkeypatch):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", "true")
    request = _make_request()
    db = AsyncMock()

    count_result = MagicMock()
    count_result.scalar.return_value = 2

    logs_result = MagicMock()
    logs_result.scalars.return_value.all.return_value = [_make_log("l1"), _make_log("l2")]

    db.execute.side_effect = [count_result, logs_result]

    response = await get_insights_logs(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        ip_address="203.0.113.10",
        status="all",
        limit=999,
        offset=10,
        db=db,
    )

    count_stmt = db.execute.call_args_list[0].args[0]
    logs_stmt = db.execute.call_args_list[1].args[0]
    assert "inference_logs.ip_address" in str(count_stmt)
    assert "inference_logs.ip_address" in str(logs_stmt)
    assert "ORDER BY inference_logs.created_at DESC, inference_logs.id DESC" in str(logs_stmt)

    assert response.pagination.limit == 200
    assert response.pagination.offset == 10
    assert response.pagination.total == 2
    assert len(response.items) == 2
    assert response.items[0].ip_address == "203.0.113.10"


@pytest.mark.asyncio
async def test_logs_can_be_found_by_request_id():
    request = _make_request()
    db = AsyncMock()
    count_result = MagicMock()
    count_result.scalar.return_value = 1
    logs_result = MagicMock()
    logs_result.scalars.return_value.all.return_value = [_make_log("l1")]
    db.execute.side_effect = [count_result, logs_result]

    await get_insights_logs(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        ip_address=None,
        request_id="trace-42",
        status="all",
        deployment_type="all",
        limit=50,
        offset=0,
        db=db,
    )

    for call in db.execute.call_args_list:
        stmt = call.args[0]
        assert "inference_logs.request_id" in str(stmt)
        assert "trace-42" in stmt.compile().params.values()


@pytest.mark.asyncio
async def test_empty_dataset_returns_zeroed_shapes():
    request = _make_request()
    db = AsyncMock()

    summary_result = MagicMock()
    summary_result.first.return_value = SimpleNamespace(
        requests=0,
        successful_requests=0,
        failed_requests=0,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        avg_latency_ms=None,
    )
    db.execute.return_value = summary_result

    summary = await get_insights_summary(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        status="all",
        db=db,
    )
    assert summary.totals.requests == 0
    assert summary.latency_ms.avg == 0.0

    timeseries_result = MagicMock()
    timeseries_result.all.return_value = []
    db.execute.return_value = timeseries_result
    timeseries = await get_insights_timeseries(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        status="all",
        granularity="day",
        db=db,
    )
    assert timeseries.buckets == []

    count_result = MagicMock()
    count_result.scalar.return_value = 0
    logs_result = MagicMock()
    logs_result.scalars.return_value.all.return_value = []
    db.execute.side_effect = [count_result, logs_result]
    logs = await get_insights_logs(
        request=request,
        start_time=_now() - timedelta(days=1),
        end_time=_now(),
        deployment_id=None,
        model=None,
        status="all",
        limit=50,
        offset=0,
        db=db,
    )
    assert logs.pagination.total == 0
    assert logs.items == []


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_filters_endpoint_returns_deployments_and_models(monkeypatch, enabled):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", str(enabled).lower())
    request = _make_request()
    db = AsyncMock()

    deployments_result = MagicMock()
    deployments_result.all.return_value = [
        SimpleNamespace(id=uuid4(), model_name="llama3", model_type="inference"),
        SimpleNamespace(id=uuid4(), model_name="mixtral", model_type="inference"),
    ]
    models_result = MagicMock()
    models_result.all.return_value = [
        SimpleNamespace(model="llama3"),
        SimpleNamespace(model="mixtral"),
    ]
    ip_addresses_result = MagicMock()
    ip_addresses_result.all.return_value = [
        SimpleNamespace(ip_address="203.0.113.10"),
        SimpleNamespace(ip_address="203.0.113.11"),
    ]
    db.execute.side_effect = [deployments_result, models_result, ip_addresses_result]

    response = await get_insights_filters(
        request=request,
        start_time=_now() - timedelta(days=7),
        end_time=_now(),
        db=db,
    )

    assert len(response.deployments) == 2
    assert response.models == ["llama3", "mixtral"]
    assert response.client_ip_logging is enabled
    assert response.ip_addresses == (["203.0.113.10", "203.0.113.11"] if enabled else [])
    assert db.execute.await_count == (3 if enabled else 2)
    assert response.status_options == ["all", "success", "error"]
    assert response.deployment_types == [
        "all", "inference", "embedding", "image_generation", "video_generation", "audio_generation", "rerank"
    ]
    for call in db.execute.await_args_list[1:]:
        sql = str(call.args[0])
        assert "inference_logs.created_at >=" in sql
        assert "inference_logs.created_at < " in sql


@pytest.mark.asyncio
async def test_disabled_ip_queries_cannot_reveal_historical_activity(monkeypatch):
    monkeypatch.delenv("INFERIA_LOG_CLIENT_IPS", raising=False)
    db = AsyncMock()
    log = _make_log("past")
    params = dict(
        request=_make_request(), db=db, start_time=_now() - timedelta(hours=1),
        end_time=_now(), ip_address=log.ip_address, deployment_id=None,
        model=None, status="all", deployment_type="all", limit=20,
    )
    assert (await get_insights_top_ips(**params)).items == []
    db.execute.assert_not_awaited()
    with pytest.raises(HTTPException) as exc:
        await get_insights_top_ips(**{**params, "request": _make_request(False)})
    assert exc.value.status_code == 401

    count = MagicMock()
    count.scalar.return_value = 1
    rows = MagicMock()
    rows.scalars.return_value.all.return_value = [log]
    db.execute.side_effect = [count, rows]
    response = await get_insights_logs(**params, request_id=None, offset=0)
    assert response.items[0].ip_address is None
    assert log.ip_address == "203.0.113.10"
    for call in db.execute.await_args_list:
        stmt = call.args[0]
        assert "inference_logs.ip_address" not in str(stmt)
        assert log.ip_address not in stmt.compile().params.values()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_deployment_log_views_respect_ip_visibility(monkeypatch, enabled):
    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", str(enabled).lower())
    db = AsyncMock()
    log = _make_log("past")
    rows = MagicMock()
    rows.scalars.return_value.all.return_value = [log]
    db.execute.return_value = rows
    params = dict(request=_make_request(), db=db, limit=20, offset=0)
    recent = await get_all_inference_logs(**params)
    specific = await get_deployment_logs(**params, deployment_id=log.deployment_id)
    assert log.ip_address == "203.0.113.10"
    assert recent[0].ip_address == specific[0].ip_address == (log.ip_address if enabled else None)
    for call in (db.execute.await_args_list[0], db.execute.await_args_list[-1]):
        assert ("inference_logs.ip_address" in str(call.args[0])) is enabled


@pytest.mark.asyncio
async def test_overview_chart_selects_only_bounded_scoped_timings():
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.first.return_value = SimpleNamespace(
        requests=3, successful_requests=3, failed_requests=0, prompt_tokens=9,
        completion_tokens=6, total_tokens=15, avg_latency_ms=20, latency_samples=3,
    )
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.all.return_value = [30, 20, 10]
    args = dict(request=_make_request(), start_time=_now()-timedelta(hours=1),
                end_time=_now(), deployment_id=None, model=None, ip_address=None,
                status="all", deployment_type="all", db=db)
    assert (await get_insights_summary(**args)).recent_latency_ms == []
    db.scalars.assert_not_awaited()
    result = await get_insights_summary(**args, include_samples=True)
    assert result.recent_latency_ms == [10, 20, 30]
    sql = str(db.scalars.call_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "model_deployments.org_id = 'org-123'" in sql and "LIMIT 48" in sql
    assert "inference_logs.created_at DESC" in sql
    assert "payload" not in sql and "ip_address" not in sql
